# MIT 6.S081 Lab 2: 系统调用 (syscall)

## 概述

本 Lab 要求你向 xv6 添加一个新的系统调用 `interpose`，实现进程沙箱化功能——限制进程可以执行的系统调用。此外，还需要利用 xv6 中的内存管理漏洞，编写攻击程序窃取另一个进程的秘密数据。

**难度**: ⭐⭐⭐

---

## 前置知识

### 系统调用机制

当用户程序调用系统调用时，执行流程如下：

1. 用户代码将系统调用号放入 `a7` 寄存器，参数放入 `a0-a5`
2. 执行 `ecall` 指令，触发 trap 切换到内核态
3. `uservec`（trampoline.S）保存用户寄存器到 trapframe
4. `usertrap()`（trap.c）识别是系统调用 trap
5. `syscall()`（syscall.c）根据 `a7` 查找并调用对应的处理函数
6. 处理函数通过 `argint()`/`argaddr()`/`argstr()` 提取参数
7. 返回值写入 `trapframe->a0`

### 添加系统调用的步骤

| 步骤 | 文件 | 操作 |
|------|------|------|
| 1 | `kernel/syscall.h` | 添加 `SYS_xxx` 编号 |
| 2 | `kernel/syscall.c` | 添加 `extern uint64 sys_xxx(void);` 原型 |
| 3 | `kernel/syscall.c` | 在 syscalls 数组添加映射 |
| 4 | `kernel/sysproc.c` 或 `sysfile.c` | 实现 `sys_xxx()` 函数 |
| 5 | `user/user.h` | 添加用户空间函数声明 |
| 6 | `user/usys.pl` | 添加 entry("xxx") 生成汇编 stub |

### proc 结构体

每个进程的 `struct proc`（kernel/proc.h）保存了进程的所有状态。本 Lab 需要添加两个字段：

```c
int interpose_mask;           // 被屏蔽的系统调用位掩码
char interpose_path[MAXPATH]; // 允许访问的路径例外
```

---

## 实现思路

### 1. interpose 系统调用

**目标**: `interpose(int mask, char *path)` 设置当前进程的系统调用过滤规则。

**mask 的含义**: mask 的第 n 位为 1 表示系统调用号 n 被屏蔽。例如：
- `mask = 0x8000` (bit 15) → 屏蔽 SYS_open
- `mask = 0x80` (bit 7) → 屏蔽 SYS_exec
- `mask = 0x8080` → 同时屏蔽 SYS_exec 和 SYS_open

**path 的含义**: 对于被屏蔽的 SYS_open 和 SYS_exec，如果操作的路径匹配 `interpose_path`，则放行。`"-"` 表示没有路径例外。

**关键实现 — syscall() 中的 mask 检查**:
```c
void syscall(void)
{
  int num;
  struct proc *p = myproc();
  num = p->trapframe->a7;

  if(num > 0 && num < NELEM(syscalls) && syscalls[num]) {
    // 检查 interpose mask
    if(p->interpose_mask & (1 << num)) {
      // 该系统调用被屏蔽
      if(num == SYS_open || num == SYS_exec) {
        char path[MAXPATH];
        if(argstr(0, path, MAXPATH) >= 0 &&
           strcmp(path, p->interpose_path) == 0) {
          // 路径匹配，放行
          p->trapframe->a0 = syscalls[num]();
          return;
        }
      }
      // 拒绝该调用
      p->trapframe->a0 = -1;
      return;
    }
    p->trapframe->a0 = syscalls[num]();
  }
}
```

**关键实现 — sys_interpose()**:
```c
uint64 sys_interpose(void)
{
  int mask;
  char path[MAXPATH];
  argint(0, &mask);
  if(argstr(1, path, MAXPATH) < 0)
    return -1;
  struct proc *p = myproc();
  p->interpose_mask = mask;
  safestrcpy(p->interpose_path, path, MAXPATH);
  return 0;
}
```

**关键实现 — fork 继承 mask**:
在 `kfork()` 中添加：
```c
np->interpose_mask = p->interpose_mask;
safestrcpy(np->interpose_path, p->interpose_path, MAXPATH);
```

### 2. attack 程序

**漏洞**: xv6 在分配新内存页面时未将内容清零（kalloc 返回的页面保留了上一个进程的数据）。

**攻击思路**:
1. `secret.c` 将秘密写入 `data[]` 数组（一个全局变量），然后退出
2. 退出后，`data[]` 所在的内存页面被释放回空闲列表
3. `attack.c` 使用 `sbrk()` 分配新内存，可能获得同一页面
4. 在新分配的内存中搜索秘密数据

**关键实现**:
```c
// secret.c 的数据布局:
// offset 0:  "This may help."  (14 字节)
// offset 16: <secret string>   (用户指定的秘密)

char *buf = sbrk(DATASIZE);  // 分配大块内存
for(int i = 0; i < DATASIZE - 32; i++){
  // 搜索 "This" 标记
  if(buf[i] == 'T' && buf[i+1] == 'h' && buf[i+2] == 'i' && buf[i+3] == 's'){
    // 标记找到，秘密在偏移 16 处
    char *secret = buf + i + 16;
    if(secret[0] != '\0'){
      printf("%s\n", secret);
      exit(0);
    }
  }
}
```

---

## 调试技巧

### 1. GDB 调试系统调用
```bash
# 终端1: 启动 QEMU + GDB
make qemu-gdb

# 终端2: 启动 GDB
gdb-multiarch
(gdb) file kernel/kernel
(gdb) target remote localhost:25000
(gdb) break syscall
(gdb) continue
```

### 2. 常见错误

| 错误现象 | 原因 | 解决方法 |
|---------|------|---------|
| interpose 不生效 | 未在 kfork 中继承 mask | 在 kfork() 中复制 mask 和 path |
| 路径匹配失败 | argstr 路径未正确获取 | 检查 argstr(0, path, MAXPATH) 返回值 |
| attack 找不到秘密 | 内存页面未被复用 | 尝试多次运行 attack，或增大 sbrk 大小 |
| 系统崩溃 | interpose_mask 未初始化 | 在 allocproc() 中初始化为 0 |

---

## 测试验证

| 测试 | 命令 | 预期行为 |
|------|------|---------|
| sandbox_mask | `sandbox 32768 - echo "hello"` | 输出 "hello" |
| sandbox_mask | `sandbox 32768 - cat README` | "cat: cannot open README" |
| sandbox_mask | `sandbox 128 - grep xv6 README` | "sandbox: exec grep failed" |
| sandbox_fork | `sandbox 32768 - sh < exec.sh` | echo 成功，ls 失败 |
| sandbox_path | `sandbox 32768 README grep xv6 README` | grep 可以打开 README |
| sandbox_path | `sandbox 32768 README grep xv6 x` | "grep: cannot open x" |
| attack | `secret xyzzy; attack` | 输出 "xyzzy" |

---

## 延伸思考

1. **沙箱安全性**: 当前 interpose 实现有什么安全隐患？进程能否绕过沙箱？
2. **更精细的控制**: 如果要实现基于路径前缀的过滤（如允许 /tmp/*），如何修改？
3. **信息泄露**: kalloc 不清零内存是设计缺陷还是权衡？Linux 怎么处理这个问题？
4. **side-channel**: 除了内存未清零，还有哪些信息泄露渠道？
