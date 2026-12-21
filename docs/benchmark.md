# 实机性能对照

用同一台机器交替启动本项目和[参考项目](https://github.com/byJoey/Actions-bbr-v3)的标准 BBR v3 内核。先按[安装验证](release.md#首发前的安装验证)确认回退可用。参考项目提供 DEB，直接比较优先使用同一套 Debian 或 Ubuntu 用户空间。Alpine 可在同一份源码上比较启用和取消逐文件优化的 APK。

## 保持条件一致

- 记录内核版本、Google 提交、编译器、CPU 型号和指令集、vCPU 数、内存、网卡驱动、队列数、MTU、网卡卸载和 sysctl。版本或调优不同的两套发行包只能比较整体表现。
- 固定同一个对端和网络路径。保留相同的 [RSS、RPS、XPS](https://docs.kernel.org/networking/scaling.html)、中断亲和性、队列和功耗设置。检查 `tc -s qdisc show` 与 `ss -tin`。测试期间监控对端 CPU 和带宽上限。
- 每组先预热，按 A、B、B、A 交替启动，至少收集五组配对结果。记录空闲和满载时的 `/proc/meminfo`、`/proc/stat`、`/proc/net/softnet_stat` 与网卡计数器。用相邻读数之差计算 CPU、steal、软中断和丢包。

## TCP 端点

仅在受控网络测试。对端运行 `iperf3 -s`，只允许测试机访问。确认流量预算，1 Gbit/s 持续 30 秒约传输 3.75 GB。将 `peer` 设为对端 IP，每一轮使用独立目录。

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

## 转发、加密与计算

| 负载 | 方法 | 重点指标 |
| --- | --- | --- |
| 转发 | 由另外两台机器发包、收包，流量经过被测机。依次使用路由、NAT 和 [flowtable](https://docs.kernel.org/networking/nf_flowtable.html)。IPv4、IPv6 分测，固定包长、流数和发包速率 | 收端 PPS、丢包率、每百万包 CPU 时间、连接跟踪占用 |
| 加密 | 同一 TLS 服务和请求集，固定 AES-128-GCM，分别关闭和开启 kTLS。查看 `/proc/net/tls_stat` 的前后差值。WireGuard 用相同对端和隧道 MTU 单测 | 有效吞吐、每 GiB CPU 时间、尾延迟 |
| 计算 | 固定绑核和线程数，运行同一版本的 `sysbench cpu --threads=1 --time=30 run` 和实际的压缩或代理负载。可另跑 `openssl speed -elapsed -seconds 5 -evp aes-128-gcm` 核对用户态加密环境 | 每秒事件数、任务用时、steal。OpenSSL 单测不能证明内核加速生效 |
| 小内存 | 按目标内存运行完整服务，观察更新、生成 initramfs、启动及连接高峰。记录 `/proc/pressure/memory` 和内核日志 | 最低 `MemAvailable`、Slab、磁盘峰值、换页与 OOM |

## 判断回归

先用同一内核重复测量，确定本机噪声和业务可接受的退化范围。报告各轮原始数据、配对差值、中位数和波动范围。吞吐、PPS 和计算速度越高越好，CPU 成本、延迟和丢包越低越好。任一关键指标持续退化就单独复查该路径。受限于线路、对端或宿主争用时，结论标记为未确定。QEMU TCG 的运行时间不参与比较。
