# 04 - Lab 4: Traps（陷阱与中断）

## 概述

本实验探索 xv6 中陷阱（trap）机制的实现，包含三个部分：

1. **RISC-V 汇编理解** — 阅读用户程序汇编代码，理解调用约定
2. **Backtrace** — 实现内核栈回溯调试工具
3. **Alarm** — 实现用户级周期性信号处理（sigalarm/sigreturn）

**实验分支**：`traps`

**初始化**：
```bash
git fetch
git checkout traps
make clean
make qemu
```

---

## 前置知识

### xv6 书章节

- **第 4 章：Traps and device interrupts** — 重点理解 trap 的三个阶段：1) 用户→内核的切换，2) trap 处理，3) 返回用户态

### 核心概念

#### Trap 处理流程

```
用户态发生 trap (系统调用/异常/中断)
        │
        ▼
  trampoline.S: uservec
  - 切换到内核页表
  - 保存用户寄存器到 trapframe
  - 跳转到 usertrap()
        │
        ▼
  kernel/trap.c: usertrap()
  - 判断 trap 类型 (syscall / device / exception)
  - 系统调用: syscall()
  - 时钟中断: yield()
  - 页错误: 杀死进程
        │
        ▼
  kernel/trap.c: usertrapret()
  - 恢复用户页表
  - 设置 sstatus.SPP = 0 (返回用户态)
  - 跳转到 trampoline.S: userret
        │
        ▼
  trampoline.S: userret
  - 从 trapframe 恢复寄存器
  - sret 返回用户态
```

#### RISC-V 调用约定

| 寄存器 | ABI 名 | 用途 | 调用者/被调用者保存 |
|--------|--------|------|-------------------|
| x0 | zero | 常量 0 | — |
| x1 | ra | 返回地址 | 调用者保存 |
| x2 | sp | 栈指针 | 被调用者保存 |
| x8 | s0/fp | 帧指针 | 被调用者保存 |
| x10-x17 | a0-a7 | 函数参数/返回值 | 调用者保存 |
| x18-x27 | s2-s11 | 保存寄存器 | 被调用者保存 |

#### 栈帧布局

```
高地址
  ┌──────────────┐
  │  参数 n       │
  │  ...          │
  │  参数 1       │
  │  返回地址 (ra) │ ◄── fp - 8
  │  保存的 fp     │ ◄── fp - 16 (= 上一帧的 fp)
  │  保存的 s1     │
  │  局部变量      │
  └──────────────┘ ◄── fp
低地址
```

---

## 实现思路

### 任务一：RISC-V 汇编理解

**目标**：阅读 `user/call.c` 编译产生的 `user/call.asm`，回答关于调用约定和汇编代码的问题。

**步骤**：
1. 运行 `make fs.img` 生成汇编文件
2. 阅读 `user/call.asm` 中的 `main`、`f`、`g` 函数
3. 回答实验页面上的 7 个问题

**关键问题与思路**：
- 函数参数通过 `a0-a7` 传递（`main` 调用 `printf` 时 `13` 存在 `a2` 中）
- 编译器可能内联小函数（`f` 和 `g` 可能不存在独立调用）
- RISC-V 是小端序（低字节在低地址）
- `jalr` 指令将 `pc+4` 存入 `ra` 寄存器

### 任务二：Backtrace

**目标**：在 `kernel/printf.c` 中实现 `backtrace()` 函数，打印内核栈的调用链。

**设计思路**：

1. 读取当前帧指针 `fp`（s0 寄存器）
2. 从 `fp - 8` 读取返回地址并打印
3. 从 `fp - 16` 读取上一帧的帧指针
4. 重复直到栈帧超出当前栈页面范围
5. 使用 `PGROUNDDOWN(fp)` 检测页面边界

**关键决策**：
- 使用 `r_fp()` 内联函数读取帧指针（必须用内联汇编，C 语言无法直接访问）
- 栈帧位于页面对齐的内存中，跨页意味着退出当前栈
- 在 `sys_pause` 系统调用中调用 `backtrace()` 以便测试

### 任务三：Alarm

**目标**：实现 `sigalarm(ticks, handler)` 和 `sigreturn()` 系统调用，使进程可以周期性地执行用户态处理函数。

#### test0: 基本调用

**设计思路**：
1. 在 `proc` 结构体中添加字段：`alarm_interval`、`alarm_handler`、`alarm_ticks`
2. 在 `usertrap()` 中检测时钟中断（`which_dev == 2`）
3. 当 `alarm_ticks` 减到 0 时，修改 `p->trapframe->epc` 为 `handler` 地址
4. 重置 `alarm_ticks`

#### test1/test2/test3: 正确恢复

**设计思路**：
1. 在触发 alarm 时保存完整的 trapframe 副本到 `proc` 结构体
2. `sigreturn()` 从保存的副本恢复 trapframe
3. 防止重入：当处理程序正在运行时不再触发新的 alarm
4. 确保 `sigreturn()` 的返回值正确（恢复原始的 `a0`）

**关键决策**：
- 必须保存 **所有** 寄存器，不仅仅是部分
- `sigreturn()` 的返回值不应覆盖恢复的 `a0`（注意 `syscall()` 函数会设置 `p->trapframe->a0`）
- 重入保护：添加 `alarm_going_off` 标志，处理程序运行期间不触发新 alarm

---

## 关键代码解析

### 任务二：Backtrace

#### kernel/riscv.h — 读取帧指针

```c
// 读取当前帧指针 (s0/fp 寄存器)
static inline uint64
r_fp()
{
  uint64 x;
  asm volatile("mv %0, s0" : "=r" (x));
  return x;
}
```

#### kernel/printf.c — backtrace 实现

```c
void
backtrace(void)
{
  printf("backtrace:\n");
  uint64 fp = r_fp();         // 当前帧指针
  uint64 page_bottom = PGROUNDDOWN(fp);  // 当前栈页底部

  while(fp > page_bottom && fp < PGROUNDUP(fp)){
    uint64 ra = *(uint64*)(fp - 8);   // 返回地址在 fp-8
    printf("%p\n", ra);
    fp = *(uint64*)(fp - 16);          // 上一帧的 fp 在 fp-16
    page_bottom = PGROUNDDOWN(fp);     // 更新页边界
  }
}
```

#### kernel/defs.h — 添加声明

```c
void            backtrace(void);
```

#### kernel/sysproc.c — 在 sys_pause 中调用

```c
uint64
sys_pause(void)
{
  backtrace();  // 打印调用栈
  return 0;
}
```

### 任务三：Alarm

#### kernel/proc.h — 扩展 proc 结构体

```c
struct proc {
  // ... 已有字段 ...
  int alarm_interval;           // alarm 间隔（ticks），0 表示禁用
  void (*alarm_handler)();      // alarm 处理函数指针
  int alarm_ticks;              // 剩余 ticks 计数
  int alarm_going_off;          // 处理函数是否正在执行（防止重入）
  struct trapframe *alarm_tf;   // 保存的 trapframe 副本
};
```

#### kernel/trap.c — usertrap 修改

```c
void
usertrap(void)
{
  // ... 已有代码 ...

  if(which_dev == 2){
    // 时钟中断
    if(p->alarm_interval > 0 && !p->alarm_going_off){
      p->alarm_ticks++;
      if(p->alarm_ticks >= p->alarm_interval){
        // 保存当前 trapframe
        p->alarm_going_off = 1;
        memmove(p->alarm_tf, p->trapframe, sizeof(struct trapframe));
        // 修改 epc 跳转到处理函数
        p->trapframe->epc = (uint64)p->alarm_handler;
        // 重置计数器
        p->alarm_ticks = 0;
      }
    }
    yield();
  }

  // ... 已有代码 ...
}
```

#### kernel/sysproc.c — sigreturn 实现

```c
uint64
sys_sigreturn(void)
{
  struct proc *p = myproc();
  // 恢复保存的 trapframe
  memmove(p->trapframe, p->alarm_tf, sizeof(struct trapframe));
  // 清除重入标志
  p->alarm_going_off = 0;
  // 返回值：恢复原始的 a0，不要覆盖
  // 注意：syscall() 会在返回前设置 p->trapframe->a0 = 返回值
  // 所以这里需要返回 p->trapframe->a0
  return p->trapframe->a0;
}
```

#### kernel/proc.c — allocproc 中初始化

```c
static struct proc*
allocproc(void)
{
  // ... 已有代码 ...

  // 分配 alarm trapframe 保存区域
  if((p->alarm_tf = (struct trapframe*)kalloc()) == 0){
    freeproc(p);
    release(&p->lock);
    return 0;
  }

  p->alarm_interval = 0;
  p->alarm_handler = 0;
  p->alarm_ticks = 0;
  p->alarm_going_off = 0;

  // ... 已有代码 ...
}
```

#### kernel/proc.c — freeproc 中释放

```c
static void
freeproc(struct proc *p)
{
  // ... 已有代码 ...
  if(p->alarm_tf)
    kfree((void*)p->alarm_tf);
  p->alarm_tf = 0;
  p->alarm_interval = 0;
  p->alarm_handler = 0;
  p->alarm_ticks = 0;
  p->alarm_going_off = 0;
  // ...
}
```

---

## 调试技巧

### 常见坑点

1. **backtrace 死循环**：忘记检查页面边界，或者栈帧指针形成环路。确保用 `PGROUNDDOWN(fp)` 检测栈页边界。

2. **backtrace 输出地址全为 0**：可能是因为编译器优化导致 `s0` 没有被用作帧指针。确保 Makefile 中有 `-fno-omit-frame-pointer` 编译选项。

3. **alarm test0 通过但 test1 失败**：处理函数返回后，被中断的代码行为异常。原因是 **没有保存和恢复寄存器**。必须保存完整的 trapframe。

4. **alarm test2 失败（调用次数不对）**：处理函数执行期间又触发了 alarm，导致重复进入。需要 `alarm_going_off` 标志防止重入。

5. **alarm test3 失败（寄存器值被破坏）**：`sigreturn()` 的返回值覆盖了原始的 `a0`。`syscall()` 函数会在系统调用返回时执行 `p->trapframe->a0 = n`，所以 `sys_sigreturn()` 必须返回 `p->trapframe->a0`（恢复后的值）。

6. **忘记在 sigalarm(ticks=0) 时禁用 alarm**：`sigalarm(0, 0)` 应该禁用 alarm 功能。在 `sys_sigalarm()` 中检查 `ticks == 0` 的情况。

### 调试方法

- **打印 trapframe**：在 `usertrap()` 中打印 `p->trapframe->epc` 检查是否正确跳转到处理函数
- **使用 addr2line**：将 backtrace 输出的地址转换为源代码行号：`riscv64-unknown-elf-addr2line -e kernel/kernel`
- **检查寄存器**：在 GDB 中使用 `info registers` 查看寄存器状态

---

## 测试验证

### Backtrace 测试

```bash
# 在 xv6 中运行
$ bttest
```

预期输出类似：
```
backtrace:
0x0000000080002cda
0x0000000080002bb6
0x0000000080002898
```

使用 `addr2line` 验证地址：
```bash
riscv64-unknown-elf-addr2line -e kernel/kernel 0x0000000080002cda
```

### Alarm 测试

```bash
# 在 xv6 中运行
$ alarmtest
```

预期输出：
```
test0 start
........alarm!
test0 passed
test1 start
...alarm!
..alarm!
...alarm!
..alarm!
...alarm!
..alarm!
test1 passed
test2 start
................alarm!
test2 passed
test3 start
test3 passed
```

### 评分脚本

```bash
./grade-lab-traps backtrace
./grade-lab-traps alarm
./grade-lab-traps
```

### 完整测试

```bash
$ usertests -q
...
ALL TESTS PASSED
```

---

## 延伸思考

1. **为什么 backtrace 不打印函数名？** xv6 内核没有符号表。Linux 内核通过 `kallsyms` 在启动时构建地址到符号名的映射。可以尝试在 xv6 中实现类似功能。

2. **sigalarm 与 UNIX 信号的区别**：UNIX 的 `signal()` 是一次性处理器（触发后重置），且信号可以在任何时候异步到达。xv6 的 sigalarm 只在时钟中断时检查，是简化版本。

3. **为什么不直接在 usertrap 中调用 handler？** 处理函数在用户态执行，不能从内核态直接调用。修改 `epc` 让 `sret` 返回到处理函数地址是最简洁的方式。

4. **硬中断 vs 软中断**：RISC-V 的时钟中断是硬中断（由 M-mode 处理），然后通过软件方式传递给 S-mode。理解这个分层对调试 trap 问题很重要。
