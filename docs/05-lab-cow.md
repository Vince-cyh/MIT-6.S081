# 05 - Lab 5: Copy-on-Write Fork（写时复制）

## 概述

本实验在 xv6 内核中实现 **Copy-on-Write (COW)** 机制，优化 `fork()` 系统调用的性能。传统 `fork()` 会复制父进程的所有用户内存页到子进程，这在以下场景中是浪费的：

- `fork()` 后紧跟 `exec()`，子进程立即丢弃复制的内存
- 父子进程共享大量只读数据（代码段、只读数据段）

COW 的核心思想：**延迟复制，按需分配**。`fork()` 时只复制页表映射，将父子进程的页都标记为只读；当任一进程尝试写入时，才分配新页并复制数据。

**实验分支**：`cow`

**初始化**：
```bash
git fetch
git checkout cow
make clean
make qemu
```

---

## 前置知识

### xv6 书章节

- **第 3 章：Page Tables** — PTE 标志位、页表操作函数
- **第 4 章：Traps** — page fault 处理机制

### 核心概念

#### 传统 fork() 的内存复制

```c
// kernel/proc.c: uvmcopy()
// 为子进程逐页分配新物理页，复制父进程内容
for(i = 0; i < sz; i += PGSIZE){
  if((pte = walk(old, i, 0)) == 0) ...
  if((mem = kalloc()) == 0) goto err;    // 分配新页
  memmove(mem, (char*)PTE2PA(*pte), PGSIZE); // 复制内容
  if(mappages(new, i, PGSIZE, (uint64)mem, flags) != 0) ...
}
```

问题：如果父进程有 1000 页，就需要 1000 次 `kalloc()` + 1000 次 `memmove()`，即使子进程永远不写这些页。

#### COW fork() 的工作原理

```
fork() 时：
  父进程 PTE:  pa=0x80001000  flags=PTE_R|PTE_U        (去掉 PTE_W)
  子进程 PTE:  pa=0x80001000  flags=PTE_R|PTE_U        (同一物理页)

写入时（page fault）：
  父进程写 → page fault → 分配新页 → 复制 → 恢复 PTE_W
  子进程写 → page fault → 分配新页 → 复制 → 恢复 PTE_W
```

#### PTE 中的 COW 标志

RISC-V PTE 有 2 个 RSW (Reserved for Software) 位，可用于自定义标志：

```c
// kernel/riscv.h
#define PTE_COW (1L << 8)  // 使用 RSW 位标记 COW 页
```

- 当 PTE 有 `PTE_COW` 但没有 `PTE_W` 时，表示这是一个 COW 页
- 当 PTE 没有 `PTE_COW` 也没有 `PTE_W` 时，表示这是原始只读页（如代码段）

---

## 实现思路

### 步骤 1：修改 uvmcopy() — 共享而非复制

**目标**：`fork()` 时将父进程的物理页直接映射到子进程，同时清除 `PTE_W` 并设置 `PTE_COW`。

```c
int
uvmcopy(pagetable_t old, pagetable_t new, uint64 sz)
{
  pte_t *pte;
  uint64 pa;
  uint flags;

  for(uint64 i = 0; i < sz; i += PGSIZE){
    if((pte = walk(old, i, 0)) == 0)
      panic("uvmcopy: pte should exist");
    if((*pte & PTE_V) == 0)
      panic("uvmcopy: page not present");

    pa = PTE2PA(*pte);
    flags = PTE_FLAGS(*pte);

    // 如果页面可写，标记为 COW
    if(flags & PTE_W){
      flags = (flags | PTE_COW) & ~PTE_W;
      *pte = PA2PTE(pa) | flags;  // 更新父进程的 PTE
    }

    // 子进程映射到同一物理页
    if(mappages(new, i, PGSIZE, pa, flags) != 0)
      goto err;

    // 增加引用计数
    refcnt_incr(pa);
  }
  return 0;

err:
  uvmunmap(new, 0, i / PGSIZE, 1);
  return -1;
}
```

### 步骤 2：修改 page fault 处理 — vmfault()

**目标**：当进程写入 COW 页时，分配新物理页并复制数据。

在 `kernel/trap.c` 的 `usertrap()` 中添加对 store page fault (scause = 15) 的处理：

```c
void
usertrap(void)
{
  // ... 已有代码 ...

  } else if((which_dev = devintr()) != 0){
    // ...
  } else {
    uint64 scause = r_scause();
    if(scause == 15){
      // Store page fault — 可能是 COW
      uint64 fault_va = r_stval();
      if(vmfault(p->pagetable, fault_va) != 0){
        p->killed = 1;
      }
    } else {
      printf("usertrap(): unexpected scause %p pid=%d\n", scause, p->pid);
      printf("            sepc=%p stval=%p\n", r_sepc(), r_stval());
      p->killed = 1;
    }
  }
  // ...
}
```

**vmfault 实现**：

```c
int
vmfault(pagetable_t pagetable, uint64 va)
{
  pte_t *pte;
  uint64 pa;
  uint flags;
  char *mem;

  if(va >= MAXVA)
    return -1;

  va = PGROUNDDOWN(va);

  pte = walk(pagetable, va, 0);
  if(pte == 0 || (*pte & PTE_V) == 0)
    return -1;

  // 检查是否是 COW 页
  if(!(*pte & PTE_COW))
    return -1;  // 不是 COW 页，真正的非法写入

  pa = PTE2PA(*pte);
  flags = PTE_FLAGS(*pte);

  // 分配新物理页
  if((mem = kalloc()) == 0)
    return -1;  // 内存不足

  // 复制旧页内容到新页
  memmove(mem, (char*)pa, PGSIZE);

  // 更新 PTE：指向新页，恢复 PTE_W，清除 PTE_COW
  *pte = PA2PTE((uint64)mem) | (flags & ~PTE_COW) | PTE_W;

  // 减少旧页的引用计数
  refcnt_decr(pa);

  // 刷新 TLB
  sfence_vma();

  return 0;
}
```

### 步骤 3：实现引用计数机制

**目标**：跟踪每个物理页被多少个页表引用，只有引用计数为 0 时才真正释放。

```c
// kernel/kalloc.c

#define PA2IDX(pa) (((pa) - KERNBASE) >> 12)
#define MAX_PAGES (PHYSTOP - KERNBASE) / PGSIZE

struct {
  struct spinlock lock;
  int count[MAX_PAGES];
} refcnt;

void
refcnt_init(void)
{
  initlock(&refcnt.lock, "refcnt");
  memset(refcnt.count, 0, sizeof(refcnt.count));
}

void
refcnt_incr(uint64 pa)
{
  acquire(&refcnt.lock);
  refcnt.count[PA2IDX(pa)]++;
  release(&refcnt.lock);
}

void
refcnt_decr(uint64 pa)
{
  acquire(&refcnt.lock);
  if(refcnt.count[PA2IDX(pa)] <= 0)
    panic("refcnt_decr: count <= 0");
  refcnt.count[PA2IDX(pa)]--;
  if(refcnt.count[PA2IDX(pa)] == 0){
    release(&refcnt.lock);
    kfree((void*)pa);  // 引用计数为 0，真正释放
    return;
  }
  release(&refcnt.lock);
}
```

### 步骤 4：修改 kalloc() 和 kfree()

```c
// kalloc: 分配时设置引用计数为 1
void *
kalloc(void)
{
  // ... 已有分配逻辑 ...
  if(r){
    memset((char*)r, 5, PGSIZE); // fill with junk
    refcnt_incr((uint64)r);       // 新增：初始化引用计数为 1
  }
  return (void*)r;
}

// kfree: 仅在引用计数为 0 时真正释放
void
kfree(void *pa)
{
  // 检查引用计数
  acquire(&refcnt.lock);
  int idx = PA2IDX((uint64)pa);
  if(refcnt.count[idx] > 0){
    // 引用计数 > 0，不释放
    release(&refcnt.lock);
    return;
  }
  release(&refcnt.lock);

  // ... 原有释放逻辑 ...
}
```

### 步骤 5：修改 copyout()

`copyout()` 通过内核虚拟地址直接写入用户页，不经过 MMU 翻译，因此不会触发 page fault。必须手动检查 COW：

```c
int
copyout(pagetable_t pagetable, uint64 dstva, char *src, uint64 len)
{
  uint64 n, va0, pa0;

  while(len > 0){
    va0 = PGROUNDDOWN(dstva);
    pa0 = walkaddr(pagetable, va0);
    if(pa0 == 0)
      return -1;

    // 检查目标页是否是 COW 页
    pte_t *pte = walk(pagetable, va0, 0);
    if(*pte & PTE_COW){
      if(vmfault(pagetable, va0) != 0)
        return -1;
      pa0 = walkaddr(pagetable, va0);  // 重新获取物理地址
    }

    n = PGSIZE - (dstva - va0);
    if(n > len)
      n = len;
    memmove((void *)(pa0 + (dstva - va0)), src, n);

    len -= n;
    src += n;
    dstva = va0 + PGSIZE;
  }
  return 0;
}
```

---

## 调试技巧

### 常见坑点

1. **忘记更新父进程的 PTE**：在 `uvmcopy()` 中，需要同时修改父进程和子进程的 PTE。如果只修改子进程的 PTE，父进程仍然可以写入共享页，导致数据不一致。

2. **原始只读页误判为 COW**：代码段本身就是只读的（没有 `PTE_W`），不应该标记为 `PTE_COW`。只有原来有 `PTE_W` 的页才需要 COW 处理。

3. **引用计数竞态**：`refcnt_incr/decr` 必须用自旋锁保护。多个 CPU 可能同时 fork 或 exit，导致计数错误。

4. **kfree 的递归调用**：`refcnt_decr()` 中调用 `kfree()`，而 `kfree()` 又检查引用计数。确保逻辑不会产生无限递归。

5. **copyout 忘记处理 COW**：这是最容易被忽略的 bug。`copyout()` 绕过 MMU，不会触发 page fault，必须手动调用 `vmfault()`。

6. **内存不足处理**：`vmfault()` 中 `kalloc()` 失败时，应该杀死进程而不是 panic。COW 页错误发生在用户态，内核应该优雅地处理。

7. **SFENCE.VMA 缺失**：修改 PTE 后没有刷新 TLB，导致 CPU 使用旧的 TLB 条目。在 `vmfault()` 更新 PTE 后必须调用 `sfence_vma()`。

### 调试方法

- **打印引用计数**：在 `kalloc()` 和 `kfree()` 中打印分配/释放的地址和引用计数
- **检查 PTE 标志**：在 `vmfault()` 中打印 `*pte` 的值，验证 `PTE_COW` 标志
- **使用 cowtest**：`cowtest` 是专门为 COW 设计的测试程序，逐项测试不同场景

---

## 测试验证

### 运行 COW 测试

```bash
# 切换到 cow 分支
git checkout cow
make clean
make qemu

# 在 xv6 中运行
$ cowtest
```

### 预期输出

```
simple: ok
simple: ok
three: ok
three: ok
three: ok
file: ok
forkfork: ok
ALL COW TESTS PASSED
```

### 评分脚本

```bash
./grade-lab-cow
```

### 完整测试

```bash
$ usertests -q
...
ALL TESTS PASSED
```

### 关键测试用例说明

| 测试 | 说明 |
|------|------|
| simple | 基本 fork + 写入，验证 COW 机制 |
| three | 三个进程共享同一物理页 |
| file | 通过文件系统间接测试 COW |
| forkfork | 嵌套 fork，测试多级引用计数 |

---

## 延伸思考

1. **COW 的性能收益有多大？** 可以通过在 `uvmcopy()` 中统计减少的 `kalloc()` 和 `memmove()` 调用次数来量化。如果 `fork()` 后紧跟 `exec()`，收益是 100%。

2. **如果物理页被大量进程共享？** 引用计数使用 `int` 类型，理论上可以溢出。实际中需要限制最大引用数或使用更大的计数类型。

3. **Linux 的 COW 实现差异**：Linux 使用反向映射（reverse mapping）来追踪引用同一物理页的所有 PTE，比简单的引用计数更复杂但更灵活。当需要回收物理页时，可以找到并修改所有引用它的 PTE。

4. **COW 与 KSM (Kernel Samepage Merging)**：KSM 是 Linux 的另一个优化，扫描不同进程的内存页，发现内容相同的页后合并为 COW 页。这在虚拟化场景中非常有用。

5. **为什么不用硬件脏位？** RISC-V 的 `PTE_D` (Dirty) 位由硬件在写入时自动设置。理论上可以用来判断是否需要 COW，但实际实现中软件标志更灵活。
