# 06 - Lab 6: Network Driver（网络驱动程序）

## 概述

本实验要求为 xv6 实现两个核心网络功能：

1. **E1000 NIC 驱动程序** — 实现数据包的发送（TX）和接收（RX）
2. **UDP 接收协议栈** — 实现 IP 层解析和 UDP 端口绑定/接收系统调用

**实验分支**：`net`

**初始化**：
```bash
git fetch
git checkout net
make clean
make qemu
```

---

## 前置知识

### xv6 书章节

- **第 6 章：Interrupts and device drivers** — 中断驱动的 I/O、设备寄存器访问

### 核心概念

#### 网络协议栈层次

```
应用层     │  用户程序 (nettest, 等)
───────────┼──────────────────────────
系统调用层 │  sys_send() / sys_recv() / sys_bind()
───────────┼──────────────────────────
传输层     │  UDP 协议处理 (net.c: udp_rx)
───────────┼──────────────────────────
网络层     │  IP 协议处理 (net.c: ip_rx)
───────────┼──────────────────────────
链路层     │  ARP + 以太网帧处理 (net.c: arp_rx)
───────────┼──────────────────────────
驱动层     │  E1000 网卡驱动 (e1000.c)
───────────┼──────────────────────────
硬件       │  QEMU 模拟的 E1000 网卡
```

#### E1000 网卡架构

E1000 使用 **描述符环（Descriptor Ring）** 进行数据包传输：

```
TX Ring (发送):
  ┌────┬────┬────┬────┬────┬────┐
  │ D0 │ D1 │ D2 │ D3 │ .. │ Dn │  描述符数组
  └────┴────┴────┴────┴────┴────┘
     ▲ TDT (Tail)    ▲ TDH (Head)

RX Ring (接收):
  ┌────┬────┬────┬────┬────┬────┐
  │ D0 │ D1 │ D2 │ D3 │ .. │ Dn │  描述符数组
  └────┴────┴────┴────┴────┴────┘
     ▲ RDH (Head)    ▲ RDT (Tail)
```

- **TDH/TDT**：TX 环的头/尾指针。E1000 从 TDH 取描述符发送，驱动程序在 TDT 放入新描述符
- **RDH/RDT**：RX 环的头/尾指针。E1000 从 RDT 取空缓冲区，驱动程序从 RDH 读取已接收的数据
- 每个描述符包含：缓冲区地址、长度、状态标志

#### 描述符格式

```c
// TX 描述符 (kernel/e1000_dev.h)
struct tx_desc {
  uint64 addr;       // 数据包缓冲区地址
  uint16 length;     // 数据包长度
  uint8 cso;         // 校验和偏移
  uint8 cmd;         // 命令字段 (E1000_TXD_CMD_EOP | E1000_TXD_CMD_RS)
  uint8 status;      // 状态 (E1000_TXD_STAT_DD = Done)
  uint8 css;         // 校验和起始
  uint16 special;
};

// RX 描述符
struct rx_desc {
  uint64 addr;       // 缓冲区地址
  uint16 length;     // 数据包长度
  uint16 csum;       // 校验和
  uint8 status;      // 状态 (E1000_RXD_STAT_DD = Done)
  uint8 errors;      // 错误标志
  uint16 special;
};
```

#### 数据包结构

```
┌──────────────────┬──────────────────┬──────────────────┬─────────────────┐
│  以太网头 (14B)   │  IP 头 (20B)      │  UDP 头 (8B)      │  UDP 负载        │
├──────────────────┼──────────────────┼──────────────────┼─────────────────┤
│ dst_mac(6)       │ version(4)       │ src_port(2)      │                 │
│ src_mac(6)       │ ihl(4)           │ dst_port(2)      │                 │
│ eth_type(2)      │ total_len(2)     │ length(2)        │                 │
│                  │ ...              │ checksum(2)      │                 │
└──────────────────┴──────────────────┴──────────────────┴─────────────────┘
```

#### 字节序问题

- 网络协议使用 **大端序**（Big-Endian / Network Byte Order）
- RISC-V CPU 使用 **小端序**（Little-Endian）
- 转换函数：`ntohs()` (16 位), `ntohl()` (32 位)

---

## 实现思路

### 任务一：E1000 驱动程序

#### e1000_transmit() — 发送数据包

**设计思路**：

1. 读取 `E1000_TDT` 寄存器获取 TX 环的尾部索引
2. 检查该位置的描述符状态是否为 `E1000_TXD_STAT_DD`（上一个传输完成）
3. 如果未完成，说明 TX 环已满，返回 -1
4. 释放之前传输缓冲区（`kfree(m->buf)`）
5. 设置新描述符的 `addr`、`length`、`cmd` 字段
6. 更新 `E1000_TDT` 寄存器（`+1 % TX_RING_SIZE`）

**关键点**：
- `cmd` 必须包含 `E1000_TXD_CMD_EOP`（End of Packet）和 `E1000_TXD_CMD_RS`（Report Status）
- 必须先检查 `DD` 位再释放旧缓冲区，否则会泄漏内存

#### e1000_recv() — 接收数据包

**设计思路**：

1. 读取 `E1000_RDT` 寄存器，加 1 取模 RX_RING_SIZE
2. 检查描述符的 `DD` 位是否置位（有新数据包）
3. 调用 `net_rx()` 将数据包传递给协议栈
4. 分配新的 `mbuf` 替换已使用的缓冲区
5. 清除描述符状态位
6. 更新 `E1000_RDT` 寄存器
7. 循环处理所有待接收的数据包

**关键点**：
- `e1000_recv()` 在中断处理循环中被调用，必须处理所有待接收的数据包
- 新 `mbuf` 必须用 `mbufalloc()` 分配并通过 `m->head` 设置描述符地址
- RDT 指向最后一个已处理描述符，所以先 +1 再检查

### 任务二：UDP 接收协议栈

#### ip_rx() — IP 层处理

**设计思路**：

1. 验证 IP 头的版本号（IPv4）和头长度
2. 检查目标 IP 是否匹配（本机 IP 或广播地址）
3. 根据协议字段分发：`IPPROTO_UDP` → `udp_rx()`
4. 处理字节序转换

#### udp_rx() — UDP 层处理

**设计思路**：

1. 解析 UDP 头，获取源端口、目标端口、长度
2. 查找是否有进程绑定了该目标端口
3. 如果有，将数据包缓存到该端口的接收队列（最多 16 个）
4. 唤醒等待该端口的进程（`wakeup()`）
5. 如果没有绑定或队列已满，丢弃数据包

#### sys_bind() — 绑定 UDP 端口

```c
uint64
sys_bind(void)
{
  int port;
  argint(0, &port);
  struct proc *p = myproc();
  // 在全局端口表中注册
  bind_port(port, p);
  return 0;
}
```

#### sys_recv() — 接收 UDP 数据包

```c
uint64
sys_recv(void)
{
  int dport;
  argint(0, &dport);
  uint64 src_addr, sport_addr, buf_addr;
  argaddr(1, &src_addr);
  argaddr(2, &sport_addr);
  argaddr(3, &buf_addr);
  int maxlen;
  argint(4, &maxlen);

  struct proc *p = myproc();

  // 等待数据包到达
  while(!has_packet(dport)){
    sleep(&port_table[dport], &port_lock);
  }

  // 从队列取出数据包
  struct udp_packet *pkt = dequeue_packet(dport);

  // 复制数据到用户空间
  copyout(p->pagetable, src_addr, ...);
  copyout(p->pagetable, sport_addr, ...);
  copyout(p->pagetable, buf_addr, pkt->data, ...);

  return pkt->len;
}
```

---

## 关键代码解析

### e1000_transmit()

```c
int
e1000_transmit(struct mbuf *m)
{
  acquire(&e1000_lock);

  // 1. 获取 TX 环尾部索引
  int td = regs[E1000_TDT];
  struct tx_desc *desc = &tx_ring[td];

  // 2. 检查上一个传输是否完成
  if(!(desc->status & E1000_TXD_STAT_DD)){
    release(&e1000_lock);
    return -1;  // TX 环已满
  }

  // 3. 释放之前的缓冲区
  if(tx_mbufs[td])
    mbuffree(tx_mbufs[td]);

  // 4. 填充描述符
  desc->addr = (uint64)m->head;
  desc->length = m->len;
  desc->cmd = E1000_TXD_CMD_EOP | E1000_TXD_CMD_RS;
  desc->status = 0;  // 清除状态

  // 5. 记录 mbuf 指针（稍后释放）
  tx_mbufs[td] = m;

  // 6. 更新 TDT 寄存器
  regs[E1000_TDT] = (td + 1) % TX_RING_SIZE;

  release(&e1000_lock);
  return 0;
}
```

### e1000_recv()

```c
void
e1000_recv(void)
{
  int rd;
  struct rx_desc *desc;
  struct mbuf *m;

  while(1){
    // 1. 计算 RDT + 1
    rd = (regs[E1000_RDT] + 1) % RX_RING_SIZE;
    desc = &rx_ring[rd];

    // 2. 检查是否有新数据包
    if(!(desc->status & E1000_RXD_STAT_DD))
      break;  // 没有更多数据包

    // 3. 更新 mbuf 长度
    m = rx_mbufs[rd];
    m->len = desc->length;

    // 4. 传递给网络栈
    net_rx(m);

    // 5. 分配新 mbuf
    m = mbufalloc(0);
    if(m == 0)
      panic("e1000_recv: mbufalloc failed");

    // 6. 设置新描述符
    desc->addr = (uint64)m->head;
    desc->status = 0;
    rx_mbufs[rd] = m;

    // 7. 更新 RDT
    regs[E1000_RDT] = rd;
  }
}
```

### e1000_intr() — 中断处理

```c
void
e1000_intr(void)
{
  // 读取中断原因寄存器
  uint32 cause = regs[E1000_ICR];

  // 处理接收中断
  e1000_recv();

  // 通知 E1000 中断已处理
  regs[E1000_IMS] = 0xFFFFFFFF;
}
```

### UDP 端口表

```c
// kernel/net.c

#define MAX_PORT 65536
#define MAX_PACKETS_PER_PORT 16

struct udp_port {
  struct spinlock lock;
  struct proc *proc;                    // 绑定该端口的进程
  struct mbuf_queue packets;            // 数据包队列
};

struct udp_port ports[MAX_PORT];

// 绑定端口
void
bind_port(int port, struct proc *p)
{
  acquire(&ports[port].lock);
  ports[port].proc = p;
  release(&ports[port].lock);
}

// 缓存接收的数据包
void
udp_rx(struct mbuf *m, uint16 sport, uint16 dport, uint32 src_ip)
{
  acquire(&ports[dport].lock);
  if(ports[dport].proc == 0){
    // 没有进程绑定该端口，丢弃
    mbuffree(m);
    release(&ports[dport].lock);
    return;
  }
  if(ports[dport].packets.count >= MAX_PACKETS_PER_PORT){
    // 队列已满，丢弃
    mbuffree(m);
    release(&ports[dport].lock);
    return;
  }
  // 加入队列
  enqueue(&ports[dport].packets, m, sport, src_ip);
  wakeup(&ports[dport]);  // 唤醒等待的进程
  release(&ports[dport].lock);
}
```

---

## 调试技巧

### 常见坑点

1. **TX 环死锁**：忘记检查 `DD` 位就覆盖描述符，导致正在传输的数据包被破坏。必须等待上一个传输完成。

2. **RX 缓冲区泄漏**：接收数据包后没有分配新 mbuf 替换，导致 RX 环逐渐耗尽缓冲区。每次 `e1000_recv()` 都必须补充新的 mbuf。

3. **忘记循环接收**：`e1000_recv()` 可能在一个中断中接收多个数据包。如果只处理一个就返回，后续数据包会丢失。

4. **字节序混淆**：IP 地址和端口号使用网络字节序（大端），直接比较会得到错误结果。使用 `ntohs()` 和 `ntohl()` 转换。

5. **锁的粒度**：`e1000_lock` 保护 TX 环操作，端口锁保护端口表。不要在持有端口锁时调用可能睡眠的函数。

6. **RDT 寄存器的含义**：RDT 指向的是 **最后一个已处理** 的描述符，而不是下一个要处理的。所以要先 `+1` 再检查。

7. **mbuf 内存管理**：`net_rx()` 消费 mbuf 后会调用 `mbuffree()`，不要在 `e1000_recv()` 中再次释放。

### 调试方法

- **抓包**：QEMU 会生成 `packets.pcap` 文件，用 `tcpdump -XXnr packets.pcap` 查看
- **打印寄存器**：在 `e1000_transmit()` 中打印 `TDH` 和 `TDT` 检查环的状态
- **检查描述符**：打印 `desc->status` 和 `desc->length` 验证数据包内容
- **逐步测试**：先用 `nettest txone` 测试发送，再用 `nettest rxone` 测试接收

---

## 测试验证

### 测试发送（txone）

终端 1（运行 Python 测试脚本）：
```bash
python3 nettest.py txone
```

终端 2（xv6）：
```bash
make qemu
$ nettest txone
```

预期输出：
```
nettest txone: OK
```

### 测试接收（rxone）

终端 1（xv6）：
```bash
make qemu
$ nettest rxone
```

终端 2（发送测试数据包）：
```bash
python3 nettest.py rxone
```

### 完整测试

终端 1：
```bash
python3 nettest.py grade
```

终端 2：
```bash
$ nettest grade
```

### 评分脚本

```bash
./grade-lab-net
```

### 抓包分析

```bash
# 查看捕获的数据包
tcpdump -XXnr packets.pcap

# 过滤 UDP 数据包
tcpdump -XXnr packets.pcap udp
```

---

## 延伸思考

1. **零拷贝网络栈**：当前实现中，数据包从网卡缓冲区复制到 mbuf，再复制到用户空间。Linux 的 `io_uring` 和 `AF_XDP` 实现了零拷贝网络 I/O，避免了这些复制。

2. **中断聚合（Interrupt Coalescing）**：E1000 支持Interrupt Throttling，可以延迟中断，一次处理多个数据包，减少中断开销。这对于高吞吐量场景很重要。

3. **多队列网卡**：现代网卡支持多个 TX/RX 队列，每个 CPU 核心使用独立队列，避免锁竞争。Linux 的 RPS/RFS 就是基于此设计。

4. **TCP 实现**：本实验只实现了 UDP 接收。TCP 需要维护连接状态、拥塞控制、重传等复杂逻辑。LwIP 是一个适合嵌入式的轻量级 TCP/IP 协议栈。

5. **DMA 与缓存一致性**：E1000 使用 DMA 直接访问内存。在具有缓存一致性的架构上这不是问题，但在某些 ARM SoC 上需要手动刷新缓存。
