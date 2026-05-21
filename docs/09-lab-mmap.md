# 09 - Lab 9: mmap（内存映射）

## 概述

本实验实现 `mmap` 系统调用，支持将文件映射到进程的虚拟地址空间，使用懒分配（lazy allocation）策略按需分配物理页面：

1. **mmap()** — 建立文件到虚拟地址的映射关系
2. **munmap()** — 解除映射，写回脏页
3. **页面错误处理** — 按需分配物理页面并填入文件内容

**实验分支**：`mmap`

**初始化**：
```bash
git fetch
git checkout mmap
make clean
make qemu
```

---

## 前置知识

### xv6 书章节

- **第 3 章：Page tables** — 页表结构、虚拟地址映射
- **第 4 章：Traps** — 页错误处理、中断流程

### 核心概念

#### mmap 的工作原理

`mmap` 将文件内容映射到进程的虚拟地址空间，使程序可以像访问内存一样访问文件：

```
用户空间:
┌──────────────────────┐
│  栈 (Stack)           │
├──────────────────────┤
│                      │
│  mmap 区域            │  ← 新映射的文件内容
│  (TRAPFRAME 下方)     │
│                      │
├──────────────────────┤
│  堆 (Heap)            │
├──────────────────────┤
│  代码 + 数据          │
└──────────────────────┘

物理内存:
┌──────┬──────┬──────┐
│ 页1  │ 页2  │ 页3  │  ← 按需分配
└──────┴──────┴──────┘
```

**关键**：`mmap` 调用时不分配物理页面，仅在页表中建立映射关系。当进程首次访问映射区域时触发页错误，在页错误处理程序中分配物理页面并读取文件内容。

#### VMA（Virtual Memory Area）

每个 mmap 映射对应一个 VMA 结构，记录映射的关键信息：

```c
struct vma {
  int valid;              // 该 VMA 是否在使用
  uint64 addr;            // 映射起始虚拟地址
  uint64 length;          // 映射长度
  int prot;               // 保护标志 (PROT_READ, PROT_WRITE)
  int flags;              // 映射标志 (MAP_SHARED, MAP_PRIVATE)
  struct file *f;         // 映射的文件
  uint64 offset;          // 文件偏移量
};
```

每个进程维护一个 VMA 数组（如 16 个），记录所有活跃的 mmap 映射。

#### MAP_SHARED vs MAP_PRIVATE

| 特性 | MAP_SHARED | MAP_PRIVATE |
|------|------------|-------------|
| 写入可见性 | 写入对其他进程可见 | 写入不可见（写时复制） |
| 写回文件 | munmap 时写回 | 不写回 |
| 共享 | 多个映射共享同一物理页 | 各进程独立副本 |

#### 懒分配（Demand Paging）

```
mmap() 调用
  │
  ├── 记录 VMA（不分配物理页面）
  │
  ▼
进程访问映射地址
  │
  ├── 触发页错误 (scause = 13/15)
  │
  ├── 在 VMA 中查找映射信息
  │
  ├── 分配物理页面
  │
  ├── 从文件读取内容填充页面
  │
  ├── 在页表中建立映射
  │
  └── 返回用户空间重新执行
```

---

## 实现思路

### VMA 结构设计

在 `proc` 结构中添加 VMA 数组：

```c
// kernel/proc.h

#define NVMA 16
#define VMA_START (TRAPFRAME - PGSIZE * NVMA * 32)  // 留足够空间

struct vma {
  int valid;
  uint64 addr;       // 映射起始地址
  uint64 length;     // 映射总长度
  int prot;          // 保护位
  int flags;         // MAP_SHARED / MAP_PRIVATE
  struct file *f;    // 映射的文件
  uint64 offset;     // 文件偏移
};

struct proc {
  // ... 现有字段
  struct vma vmas[NVMA];  // VMA 表
};
```

**地址选择**：mmap 区域放在 TRAPFRAME 下方。每次 mmap 分配新地址时，从上往下（或从下往上）寻找空闲区域。

### mmap 系统调用

```c
uint64
sys_mmap(void)
{
  uint64 addr;
  int length, prot, flags, fd;
  struct file *f;

  if(argaddr(0, &addr) < 0 || argint(1, &length) < 0 ||
     argint(2, &prot) < 0 || argint(3, &flags) < 0 ||
     argint(4, &fd) < 0)
    return -1;

  struct proc *p = myproc();
  f = p->ofile[fd];

  // 权限检查：MAP_SHARED 要求文件可写
  if((flags & MAP_SHARED) && (prot & PROT_WRITE) && !writable(f))
    return -1;

  // 查找空闲 VMA
  struct vma *v = 0;
  for(int i = 0; i < NVMA; i++) {
    if(!p->vmas[i].valid) {
      v = &p->vmas[i];
      break;
    }
  }
  if(v == 0)
    return -1;

  // 计算映射地址（在进程地址空间的高位区域）
  // 简单策略：每次 mmap 在前一个 VMA 下方分配
  uint64 map_addr = VMA_START;
  for(int i = 0; i < NVMA; i++) {
    if(p->vmas[i].valid && p->vmas[i].addr < map_addr) {
      // 已有 VMA，调整起始位置
    }
  }
  // 更简单的策略：固定从某个地址开始，每次递减
  v->addr = map_addr;
  v->length = length;
  v->prot = prot;
  v->flags = flags;
  v->f = f;
  v->offset = 0;
  v->valid = 1;

  // 增加文件引用计数，防止文件被关闭
  filedup(f);

  return v->addr;
}
```

**核心洞察**：`mmap` 只做"登记"——在 VMA 中记录映射信息，不分配任何物理页面。真正的分配发生在页错误时。

### 页错误处理

修改 `usertrap()` 中的页错误处理：

```c
// kernel/trap.c: usertrap()

} else if(r_scause() == 13 || r_scause() == 15) {
  // 页错误：加载缺页 (13) 或存储缺页 (15)
  uint64 fault_addr = r_stval();
  uint64 va = PGROUNDDOWN(fault_addr);

  struct proc *p = myproc();

  // 在 VMA 中查找包含 fault_addr 的映射
  struct vma *v = 0;
  for(int i = 0; i < NVMA; i++) {
    if(p->vmas[i].valid &&
       va >= p->vmas[i].addr &&
       va < p->vmas[i].addr + p->vmas[i].length) {
      v = &p->vmas[i];
      break;
    }
  }

  if(v == 0) {
    // 不是 VMA 区域的页错误，杀死进程
    p->killed = 1;
  } else {
    // 权限检查
    if(r_scause() == 15 && !(v->prot & PROT_WRITE)) {
      // 写缺页但没有写权限
      p->killed = 1;
    } else {
      // 分配物理页面
      char *mem = kalloc();
      if(mem == 0) {
        p->killed = 1;
      } else {
        memset(mem, 0, PGSIZE);

        // 从文件读取内容
        uint64 file_offset = v->offset + (va - v->addr);
        ilock(v->f->ip);
        readi(v->f->ip, 0, (uint64)mem, file_offset, PGSIZE);
        iunlock(v->f->ip);

        // 建立页表映射
        int perm = PTE_U;
        if(v->prot & PROT_READ)  perm |= PTE_R;
        if(v->prot & PROT_WRITE) perm |= PTE_W;

        if(mappages(p->pagetable, va, PGSIZE, (uint64)mem, perm) != 0) {
          kfree(mem);
          p->killed = 1;
        }
      }
    }
  }
}
```

**关键点**：
- 页错误地址用 `PGROUNDDOWN()` 对齐到页边界
- 需要根据 VMA 的保护位设置 PTE 权限
- 读取文件时需要先获取 inode 锁

### munmap 系统调用

```c
uint64
sys_mmap(void) { ... }  // 已实现

uint64
sys_munmap(void)
{
  uint64 addr;
  int length;

  if(argaddr(0, &addr) < 0 || argint(1, &length) < 0)
    return -1;

  struct proc *p = myproc();

  // 查找对应的 VMA
  struct vma *v = 0;
  for(int i = 0; i < NVMA; i++) {
    if(p->vmas[i].valid && addr >= p->vmas[i].addr &&
       addr < p->vmas[i].addr + p->vmas[i].length) {
      v = &p->vmas[i];
      break;
    }
  }
  if(v == 0)
    return -1;

  // 处理映射范围内的每个页面
  uint64 va = PGROUNDDOWN(addr);
  uint64 va_end = PGROUNDUP(addr + length);

  for(; va < va_end && va < v->addr + v->length; va += PGSIZE) {
    pte_t *pte = walk(p->pagetable, va, 0);
    if(pte && (*pte & PTE_V)) {
      // 如果是 MAP_SHARED 且页面被修改过，写回文件
      if((v->flags & MAP_SHARED) && (*pte & PTE_D)) {
        uint64 file_offset = v->offset + (va - v->addr);
        struct file *f = v->f;
        ilock(f->ip);
        writei(f->ip, 0, va, file_offset, PGSIZE);
        iunlock(f->ip);
      }

      // 释放物理页面
      uint64 pa = PTE2PA(*pte);
      kfree((void*)pa);

      // 清除页表项
      *pte = 0;
    }
  }

  // 检查是否整个 VMA 都被取消映射
  if(va_end >= v->addr + v->length) {
    // 整个 VMA 被取消映射
    fileclose(v->f);
    v->valid = 0;
  } else if(addr == v->addr) {
    // 从头部部分取消映射
    v->addr = va_end;
    v->offset += (va_end - addr);
    v->length -= (va_end - addr);
  } else {
    // 从尾部部分取消映射
    v->length -= (va_end - addr);
  }

  return 0;
}
```

**关键点**：
- `MAP_SHARED` 的脏页（`PTE_D` 位标记）必须写回文件
- 部分取消映射时需要调整 VMA 的 addr/offset/length
- 整个 VMA 取消映射时关闭文件引用

### 进程退出时的 VMA 清理

在 `freeproc()` 中添加 VMA 清理：

```c
// kernel/proc.c: freeproc()

static void
freeproc(struct proc *p)
{
  // ... 现有代码

  // 清理 VMA
  for(int i = 0; i < NVMA; i++) {
    if(p->vmas[i].valid) {
      // 释放所有映射的页面
      struct vma *v = &p->vmas[i];
      for(uint64 va = v->addr; va < v->addr + v->length; va += PGSIZE) {
        pte_t *pte = walk(p->pagetable, va, 0);
        if(pte && (*pte & PTE_V)) {
          if((v->flags & MAP_SHARED) && (*pte & PTE_D)) {
            uint64 file_offset = v->offset + (va - v->addr);
            ilock(v->f->ip);
            writei(v->f->ip, 0, va, file_offset, PGSIZE);
            iunlock(v->f->ip);
          }
          uint64 pa = PTE2PA(*pte);
          kfree((void*)pa);
          *pte = 0;
        }
      }
      fileclose(v->f);
      v->valid = 0;
    }
  }

  // ... 释放其他资源
}
```

### fork 中的 VMA 处理

`fork()` 时子进程需要继承父进程的 VMA，但物理页面可以延迟分配（COW）或立即复制：

```c
// kernel/proc.c: uvmcopy() 或 fork 中

// 在 fork 中复制 VMA
for(int i = 0; i < NVMA; i++) {
  if(p->vmas[i].valid) {
    np->vmas[i] = p->vmas[i];
    filedup(np->vmas[i].f);  // 增加文件引用
    // 注意：VMA 区域的页表映射会在 uvmcopy 中处理
    // 或者可以不复制 VMA 区域的页面，让子进程按需触发页错误
  }
}
```

**简化方案**：VMA 区域的页面不立即复制，让子进程通过页错误按需分配。子进程的 VMA 继承父进程的映射信息即可。

---

## 关键代码解析

### writei 的地址空间

`writei()` 默认从用户空间读取数据。mmap 的脏页写回需要传递虚拟地址，让 `writei` 从用户页表读取：

```c
// writei 签名
int writei(struct inode *ip, int user_src, uint64 src, uint off, uint n);

// 脏页写回
writei(f->ip, 1, va, file_offset, PGSIZE);  // user_src=1 表示用户空间地址
```

注意 `writei` 的第二个参数 `user_src`：0 表示内核地址，1 表示用户地址。mmap 写回脏页时使用用户虚拟地址，应传 1。

### PTE_D（Dirty）位

RISC-V 的页表项有 `PTE_D`（Dirty）位，当页面被写入时硬件自动设置。我们可以用它判断页面是否需要写回：

```c
if(*pte & PTE_D) {
  // 页面被修改过，需要写回
}
```

### 地址空间布局

```
MAXVA ──────────────
                    │
TRAPFRAME           │  (TRAPFRAME 页)
                    │
────────────────    │  mmap 区域（向下增长）
  VMA 0             │
────────────────    │
  VMA 1             │
────────────────    │
                    │
  堆 (brk)          │  (向上增长)
                    │
  数据段             │
  代码段             │
────────────────    │
 0x0                │
```

mmap 区域放在 TRAPFRAME 下方，向下增长。每次 `mmap` 在当前最低 VMA 下方分配新区域。

### 文件偏移计算

映射区域中的虚拟地址到文件偏移的转换：

```
文件偏移 = VMA.offset + (虚拟地址 - VMA.addr)
```

例如：VMA 从地址 0x3FFFF000 开始，文件偏移为 0，则地址 0x3FFFF000 对应文件偏移 0，地址 0x3FFFF000 + PGSIZE 对应文件偏移 PGSIZE。

---

## 调试技巧

### 常见坑点

1. **忘记写回 MAP_SHARED 脏页**：如果 `munmap` 时不检查 `PTE_D` 位并写回，MAP_SHARED 映射的修改会丢失。这是最常见的失分点。

2. **部分取消映射处理不当**：`munmap` 可能只取消部分映射。需要正确处理三种情况：头部取消、尾部取消、全部取消。文件偏移也要相应调整。

3. **文件引用计数**：`mmap` 时必须 `filedup()` 增加文件引用，`munmap` 时 `fileclose()` 减少。否则文件可能被提前关闭，后续页错误读取失败。

4. **页错误中的权限检查**：存储缺页（scause=15）时需要检查 VMA 是否有写权限。如果只允许读却尝试写，应杀死进程。

5. **readi/writei 的锁**：调用 `readi`/`writei` 前必须持有 inode 锁（`ilock`），否则会 panic。

6. **VMA 地址计算错误**：每次 `mmap` 应分配不重叠的地址区域。如果地址计算不当，多个 VMA 会重叠，导致数据混乱。

7. **freeproc 中的 VMA 清理**：进程退出时必须清理所有 VMA，包括写回脏页和关闭文件。遗漏会导致文件描述符泄漏。

8. **writei 使用虚拟地址**：mmap 脏页写回时，数据在用户空间页面中。`writei` 的 `user_src` 参数应为 1，表示从用户空间读取。

9. **大文件映射时的最后一页**：如果文件大小不是 PGSIZE 的整数倍，最后一页的部分内容应从文件读取，其余部分为零。

### 调试方法

- **打印 VMA 信息**：在 `mmap`/`munmap` 中打印 VMA 的 addr、length、flags
- **打印页错误**：在 `usertrap` 中打印 fault_addr、scause、对应的 VMA
- **检查脏页写回**：在写回代码中打印写入的地址和偏移
- **使用 mmaptest**：逐步测试，先测试 MAP_PRIVATE 再测试 MAP_SHARED
- **检查文件内容**：写入后用 `cat` 或 `hexdump` 检查文件内容是否正确

---

## 测试验证

### 基本测试

```bash
$ mmaptest
```

测试内容：
- `mmap` 返回有效地址
- 读取映射区域（触发页错误）
- 写入映射区域
- `munmap` 解除映射
- MAP_SHARED 写回验证
- MAP_PRIVATE 隔离验证
- 多文件映射
- fork 后的映射行为

### 评分脚本

```bash
./grade-lab-mmap
```

### 手动测试步骤

```bash
# 1. 创建测试文件
$ echo hello > f1

# 2. 测试 mmap 读取
$ mmaptest

# 3. 测试 MAP_SHARED 写回
$ mmaptest_shared
```

---

## 延伸思考

1. **mmap 与 malloc**：Linux 的 `malloc` 可以用 `mmap` 分配大块内存（匿名映射，fd=-1）。对于小于 128KB 的分配通常用 `brk`，大于 128KB 的用 `mmap`。匿名映射没有文件后端，页错误时分配零页面。

2. **Demand Paging 的性能优势**：懒分配避免了为从未访问的页面分配物理内存和读取磁盘。对于稀疏访问的大文件映射（如数据库的索引文件），节省大量内存和 I/O。

3. **mmap 与 I/O 对比**：`read`/`write` 需要内核缓冲区到用户缓冲区的数据拷贝。`mmap` 让用户程序直接访问页缓存（page cache），避免了这次拷贝，这就是"零拷贝"的一种形式。

4. **Page Cache 统一**：Linux 中 mmap 和 read/write 共享同一个 page cache。通过 mmap 修改的页面立即可被 read 读取到，反之亦然。xv6 的实现中，mmap 和 bread/bwrite 使用不同的路径，可能存在一致性问题。

5. **mprotect 与保护位**：Linux 的 `mprotect` 系统调用可以动态修改映射区域的保护位。这对 JIT 编译器很重要——先映射为可读写，写入代码后改为可读可执行。

6. **Huge Pages**：现代处理器支持大页面（2MB、1GB），减少 TLB miss。Linux 支持 `mmap` 时指定 `MAP_HUGETLB` 使用大页面。数据库和虚拟化工作负载受益显著。
