/* Exercise the booted TCP stack without external connectivity. */
#define _DEFAULT_SOURCE
#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define CHECK(expr) do { if ((expr) < 0) { perror(#expr); exit(1); } } while (0)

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
    CHECK(getsockopt(peer, IPPROTO_TCP, TCP_CONGESTION, algorithm, &len));
    if (strcmp(algorithm, expected) != 0) {
        fprintf(stderr, "Unexpected TCP algorithm %s\n", algorithm);
        exit(1);
    }

    char sent[4096], received[4096];
    memset(sent, 0x5a, sizeof(sent));
    if (send(peer, sent, sizeof(sent), 0) != (ssize_t)sizeof(sent) ||
        recv(client, received, sizeof(received), MSG_WAITALL) != (ssize_t)sizeof(received) ||
        memcmp(sent, received, sizeof(sent)) != 0) {
        fprintf(stderr, "Loopback transfer failed\n");
        exit(1);
    }
    printf("IPv%d TCP %s: %zu bytes verified\n", family == AF_INET ? 4 : 6,
           algorithm, sizeof(received));
    close(peer);
    close(client);
    close(server);
}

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
