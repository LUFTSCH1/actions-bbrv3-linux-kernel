/* Exercise the booted TCP stack without external connectivity. */
#define _DEFAULT_SOURCE
#include <arpa/inet.h>
#include <netinet/tcp.h>
#ifdef TEST_KTLS
#include <linux/tls.h>
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define CHECK(expr) do { if ((expr) < 0) { perror(#expr); exit(1); } } while (0)

// Check the exact transfer size and bytes on the connected loopback pair. MSG_WAITALL can still
// return a short result on error or disconnect.
// https://man7.org/linux/man-pages/man2/send.2.html#DESCRIPTION
// https://man7.org/linux/man-pages/man2/recv.2.html#DESCRIPTION
static void exchange(int peer, int client)
{
    char sent[4096], received[4096];
    memset(sent, 0x5a, sizeof(sent));
    if (send(peer, sent, sizeof(sent), 0) != (ssize_t)sizeof(sent) ||
        recv(client, received, sizeof(received), MSG_WAITALL) != (ssize_t)sizeof(received) ||
        memcmp(sent, received, sizeof(sent)) != 0) {
        fprintf(stderr, "Loopback transfer failed\n");
        exit(1);
    }
}

// Supply matching test state to the two directions after enabling the TLS ULP. This exercises
// kernel record processing on an isolated socket pair.
// https://docs.kernel.org/networking/tls.html#creating-a-tls-connection
// https://docs.kernel.org/networking/tls.html#sending-tls-application-data
#ifdef TEST_KTLS
/* Exercise the kernel record layer on a private loopback pair. No TLS handshake. */
static void enable_ktls(int peer, int client)
{
    struct tls12_crypto_info_aes_gcm_128 crypto = {
        .info = { .version = TLS_1_2_VERSION, .cipher_type = TLS_CIPHER_AES_GCM_128 },
    };
    /* A fresh key for each connection. The VM has no external peer. */
    FILE *random = fopen("/dev/urandom", "rb");
    if (!random || fread(crypto.key, 1, sizeof(crypto.key), random) != sizeof(crypto.key)) {
        perror("read test key");
        exit(1);
    }
    fclose(random);
    CHECK(setsockopt(peer, IPPROTO_TCP, TCP_ULP, "tls", sizeof("tls")));
    CHECK(setsockopt(client, IPPROTO_TCP, TCP_ULP, "tls", sizeof("tls")));
    CHECK(setsockopt(peer, SOL_TLS, TLS_TX, &crypto, sizeof(crypto)));
    CHECK(setsockopt(client, SOL_TLS, TLS_RX, &crypto, sizeof(crypto)));
}
#endif

// Bind an ephemeral loopback port and exercise each address family independently. No test traffic
// should leave the guest or host.
// https://man7.org/linux/man-pages/man7/tcp.7.html#DESCRIPTION
static void transfer(int family, const char *expected)
{
    struct sockaddr_storage addr = { .ss_family = family };
    struct sockaddr *sa = (struct sockaddr *)&addr;
    socklen_t size;
    if (family == AF_INET) {
        struct sockaddr_in *v4 = (struct sockaddr_in *)sa;
        v4->sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        size = sizeof(*v4);
    } else {
        struct sockaddr_in6 *v6 = (struct sockaddr_in6 *)sa;
        v6->sin6_addr = in6addr_loopback;
        size = sizeof(*v6);
    }

    int server = socket(family, SOCK_STREAM, 0);
    int client = socket(family, SOCK_STREAM, 0);
    CHECK(server);
    CHECK(client);
    CHECK(bind(server, sa, size));
    CHECK(listen(server, 1));
    CHECK(getsockname(server, sa, &size));
    CHECK(connect(client, sa, size));
    int peer = accept(server, NULL, NULL);
    CHECK(peer);
    char algorithm[32] = {0};
    socklen_t len = sizeof(algorithm);
    // Inspect the accepted socket before exchanging data. The namespace default alone cannot
    // prove which algorithm the connected socket inherited.
    // https://docs.kernel.org/networking/ip-sysctl.html#tcp-variables
    CHECK(getsockopt(peer, IPPROTO_TCP, TCP_CONGESTION, algorithm, &len));
    if (strcmp(algorithm, expected) != 0) {
        fprintf(stderr, "Unexpected TCP algorithm %s\n", algorithm);
        exit(1);
    }

    exchange(peer, client);
    printf("IPv%d TCP %s verified\n", family == AF_INET ? 4 : 6, algorithm);
#ifdef TEST_KTLS
    enable_ktls(peer, client);
    exchange(peer, client);
    printf("IPv%d kTLS AES-128-GCM verified\n", family == AF_INET ? 4 : 6);
#endif
    close(peer);
    close(client);
    close(server);
}

// Run both families in the guest. Permit an explicit IPv4-only host probe when loopback has no
// IPv6 address.
// https://docs.kernel.org/networking/ip-sysctl.html#tcp-variables
int main(int argc, char **argv)
{
    if (argc != 2 && !(argc == 3 && strcmp(argv[2], "--ipv4-only") == 0))
        return 2;
    alarm(30);
    transfer(AF_INET, argv[1]);
    if (argc == 2)
        transfer(AF_INET6, argv[1]);
    return 0;
}
