# 实机性能对照

用同一台机器交替启动本项目和[参考项目](https://github.com/byJoey/Actions-bbr-v3)的标准 BBR v3 内核。先按[安装验证](release.md#首发前的安装验证)确认回退可用。参考项目提供 DEB，直接比较优先使用同一套 Debian 或 Ubuntu 用户空间。Alpine 可在同一份源码上比较启用和取消逐文件优化的 APK。

## 保持条件一致

- 记录内核版本、Google 提交、编译器、CPU 型号和指令集、vCPU 数、内存、网卡驱动、队列数、MTU、网卡卸载和 sysctl。版本或调优不同的两套发行包只能比较整体表现。
- 固定同一个对端和网络路径。保留相同的 [RSS、RPS、XPS](https://docs.kernel.org/networking/scaling.html)、中断亲和性、队列和功耗设置。检查 `tc -s qdisc show` 与 `ss -tin`。测试期间监控对端 CPU 和带宽上限。
- 每组先预热，按 A、B、B、A 交替启动，至少收集五组配对结果。记录空闲和满载时的 `/proc/meminfo`、`/proc/stat`、`/proc/net/softnet_stat` 与网卡计数器。用相邻读数之差计算 CPU、steal、软中断和丢包。

## TCP 端点

仅在受控网络测试。记录两端的 `iperf3 --version`，对端运行 `iperf3 -s`，只允许测试机访问。将 `peer` 设为对端 IP，每一轮使用独立目录。下面四次传输均不限速，若各跑满 1 Gbit/s，含预热的载荷合计约 16.5 GB。

```sh
out=$(mktemp -d)
uname -a > "$out/kernel"
for flows in 1 4
do
    iperf3 -c "${peer:?set peer}" -P "$flows" -O 3 -t 30 -J > "$out/send-$flows.json"
    iperf3 -c "$peer" -R -P "$flows" -O 3 -t 30 -J > "$out/receive-$flows.json"
done
printf '%s\n' "$out"
```

[iperf3](https://software.es.net/iperf/invoking.html) 正向测本机 TCP 发送，`-R` 由对端发送。分别记录接收端有效吞吐、发送端重传和每 GiB 消耗的 CPU 时间。用固定请求速率的独立客户端并行测业务 P50、P99 延迟，吞吐测试本身不提供请求延迟。

流量有限时按每流速率、流数和总时长估算载荷。`-O` 的预热也消耗流量。例如单流用 `-b 24M`，四流用 `-P 4 -b 6M`，配合 `-O 1 -t 7` 每次约 24 MB。另为协议头、确认包、重传和其他连接留出余量。每轮核对网卡收发字节增量，重启前结算，按服务商口径复核账单。限速短测用于比较相同负载下的交付和重传，无法测出线路上限。

## 定位重传与单向丢包

把原厂内核记作 A，项目内核记作 B。按发送端、接收端的顺序依次测 BB、BA、AA、AB，再按相反顺序返回。每次只切一端，记录两端的 boot ID。换机、换方向或换端口后另起一组。同一轮启动内的多次测量共享环境，统计时保留启动批次。

切换算法时，每次传输前在对端运行一次 `iperf3 -s -1`。iperf3 3.18 服务端可能沿用上次的 `-C cubic` 设置，导致下一次 `-R` 仍用 CUBIC。上游在 [3.19](https://github.com/esnet/iperf/discussions/1886) 修复了这个问题。

传输中用 `ss -tin` 按端口和字节增量找出发送端的数据连接，排除控制连接。核对每条流的算法和 JSON 的 `end.sender_tcp_congestion`，不符时单列并重测。

1. **固定发送算法。** 先在两种内核上都用 `-C cubic`，再在同一次 B 启动内交替测 CUBIC 和默认 BBR3。
2. **匹配负载。** 按 [ESnet 的参数说明](https://software.es.net/iperf/invoking.html)，`-P 4 -b 100M` 的目标合计为 400 Mbit/s。若实际吞吐不同，降低目标再测。单独标记使用 `--fq-rate` 的轮次。
3. **核对交付量。** 从同一次测试的 JSON 计算 `end.sum_sent.retransmits × 2^30 / end.sum_received.bytes`。同时列出实际吞吐和重传次数。该比值是每 GiB 接收数据对应的重传次数。[RFC 6349](https://www.rfc-editor.org/rfc/rfc6349.html#section-4.2) 的 TCP 效率需要重传字节数。包含预热和其他连接的整机计数另列。
4. **定位乱序。** 对比两端的队列丢弃、网卡错误、softnet 丢包、乱序队列与 DSACK。乱序可能引发[误重传](https://www.rfc-editor.org/rfc/rfc8985.html)。需要抓取证据时只记录测试流的方向、序号和长度，核对采集丢包。受 [GSO、GRO](https://www.kernel.org/doc/html/latest/networking/segmentation-offloads.html) 影响，两端应按每条连接的字节范围匹配。再在隔离的网络命名空间中用 [netem](https://man7.org/linux/man-pages/man8/tc-netem.8.html) 固定双向延迟复测，保留公网网卡原配置。
5. **分段核对 UDP。** 依据 [RFC 7680](https://www.rfc-editor.org/rfc/rfc7680.html) 明确方向、包长、发送间隔和收包等待时间。按序号去重，对齐应用发送、网卡出口、对端入口、应用接收四个计数。普通 UDP 与 WireGuard 固定相同外层包长和端口，再单独改变包长、方向或对端。[来宾网卡的发送计数](https://docs.kernel.org/networking/statistics.html) 无法证明数据已经离开宿主机。只报告两个观测点之间的差额。

### 区分分段、排队和请求延迟

在两端分别用 `tc -s qdisc show` 核对测试接口的出口计数增量。对 [fq_codel](https://www.rfc-editor.org/rfc/rfc8290.html) 分开记录 `dropped`、`drop_overlimit` 和 `ecn_mark`。队列更换时计数会重置，每次切换后重新取基线。TCP 重传还可能来自路径丢包、乱序或 ACK 延迟。若 [fq](https://man7.org/linux/man-pages/man8/tc-fq.8.html) 的 [`flows_plimit`](https://github.com/torvalds/linux/blob/master/net/sched/sch_fq.c) 增加，说明有流触及该接口的单流排队上限。接收端出口还承载 ACK 和其他连接，单凭这个计数无法判断哪条流丢包，也不能据此计算正向丢包率。

在同一台来宾中用两对 veth 连接发送端、路由器和接收端，三者各用一个网络命名空间。只在路由器中开启转发。在它通往两端的出口各加一半目标往返延迟，让 [netem](https://man7.org/linux/man-pages/man8/tc-netem.8.html) 处于发送端 TCP 队列之后。先用空载 ping 核对时延。

1. 保持端点队列一致，先用默认卸载设置，再仅在这两对 veth 上关闭 TSO、GSO 和 GRO。记录实际开关和 CPU 成本。若差距缩小，再逐项切换以区分各项影响。
2. 固定卸载设置，在数据方向加限速和有限队列。队列要容纳延迟期间在途的包，另给突发留出空间。分别测试低于和高于瓶颈的负载。记录每轮前后各出口的丢弃量，单列 iperf3 预热区间的重传。队列计数包含预热和控制流量。
3. 在相同负载下只切换发送端的 `fq` 和 `fq_codel`。用独立连接定时发送小请求，报告样本量、超时和延迟分位数。将请求耗时与 [iperf3 采样的 TCP RTT](https://github.com/esnet/iperf/blob/3.18/src/iperf_api.c) 分开列出。

三端共享同一台来宾的 CPU。记录实际抢占、软中断占用及发包间隔偏差。定时器精度会影响 netem 的限速和突发，隔离测试也没有经过 VirtIO 网卡与宿主机网络。

## 转发、加密与计算

| 负载 | 方法 | 重点指标 |
| --- | --- | --- |
| 转发 | 由另外两台机器发包、收包，流量经过被测机。依次使用路由、NAT 和 [flowtable](https://docs.kernel.org/networking/nf_flowtable.html)。IPv4、IPv6 分测，固定包长、流数和发包速率 | 收端 PPS、丢包率、每百万包 CPU 时间、连接跟踪占用 |
| 加密 | 同一 TLS 服务和请求集，固定 AES-128-GCM，分别关闭和开启 kTLS。查看 `/proc/net/tls_stat` 的前后差值。WireGuard 用相同对端和隧道 MTU 单测 | 有效吞吐、每 GiB CPU 时间、尾延迟 |
| 计算 | 固定绑核和线程数，运行同一版本的 `sysbench cpu --threads=1 --time=30 run` 和实际的压缩或代理负载。可另跑 `openssl speed -elapsed -seconds 5 -evp aes-128-gcm` 核对用户态加密环境 | 每秒事件数、任务用时、steal。OpenSSL 单测不能证明内核加速生效 |
| 小内存 | 按目标内存运行完整服务，观察更新、生成 initramfs、启动及连接高峰。记录 `/proc/pressure/memory` 和内核日志 | 最低 `MemAvailable`、Slab、磁盘峰值、换页与 OOM |

## 判断回归

先用同一内核重复测量，确定本机噪声和业务可接受的退化范围。报告各轮原始数据、配对差值、中位数和波动范围。吞吐、PPS 和计算速度越高越好，CPU 成本、延迟和丢包越低越好。任一关键指标持续退化就单独复查该路径。受限于线路、对端或宿主争用时，结论标记为未确定。QEMU TCG 的运行时间不参与比较。
