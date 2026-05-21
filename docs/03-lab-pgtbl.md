# 03 - Lab 3: Page Tables（页表）

## 概述

本实验深入探索 RISC-V 页表机制，通过修改 xv6 内核的虚拟内存管理代码来实现三个功能：

1. **Speed up system calls** — 通过共享只读页面加速 `getpid()` 系统调用
2. **Print a page table** — 实现页表可视化函数 `vmprint()`
3. **Superpages** — 实现 2MB 超级页面支持

**实验分支**：`pgtbl`

**初始化**：
```bash
git fetch
git checkout pgtbl
make clean
make qemu
```

---

## 前置知识

### xv6 书章节

- **第 3 章：Page Tables** — 重点理解三级页表结构、PTE 格式、虚拟地址翻译过程

### 核心概念

#### RISC-V 三级页表结构

RISC-V 39 位虚拟地址被划分为：

```
| L2 (9 bits) | L1 (9 bits) | L0 (9 bits) | Offset (12 bits) |
|   38..30    |   29..21    |   20..12    |     11..0         |
```

- 每级页表包含 512 个 PTE（Page Table Entry）
- 每个 PTE 占 8 字节，一个页表恰好占一页（4096 字节）
- 最终物理地址 = PTE 中的 PPN << 12 | Offset

#### PTE 格式

```
| PPN (44 bits) | RSW | D | A | G | U | X | W | R | V |
```

关键标志位：
- `V` (Valid)：PTE 是否有效
- `R/W/X`：读/写/执行权限
- `U`：用户模式是否可访问
- `A` (Accessed)：页面被访问过
- `D` (Dirty)：页面被写入过
- `RSW` (Reserved for Software)：留给软件使用的 2 位

#### xv6 内存布局（kernel/memlayout.h）

```
  MAXVA = 2^38 - 1
  ┌──────────────┐ 0x3FFFFFFF
  │  TRAPFRAME   │ 0x3FFFFFE000
  ├──────────────┤
  │  TRAMPOLINE  │ 0x3FFFFFE000 (与内核映射共享)
  ├──────────────┤
  │  用户栈       │
  ├──────────────┤
  │  ...          │
  ├──────────────┤
  │  用户数据/代码 │
  ├──────────────┤
  │  USYSCALL     │ 0x3FFFFFD000 (本实验新增)
  ├──────────────┤
  │  ...          │
  └──────────────┯ 0x0
```

---

## 实现思路

### 任务一：Speed up system calls (ugetpid)

**目标**：在用户空间和内核之间共享一个只读页面，存储 `pid`，使用户程序无需陷入内核即可获取进程 ID。

**设计思路**：

1. 在 `memlayout.h` 中定义 `USYSCALL` 虚拟地址
2. 定义 `struct usyscall` 结构体，包含 `pid` 字段
3. 在 `proc.c` 的 `allocproc()` 中分配物理页并映射
4. 在 `proc.c` 的 `freeproc()` 中释放该页
5. 用户程序通过 `ugetpid()` 直接读取共享页面

**关键决策**：
- 共享页面设为 **只读**（`PTE_R | PTE_U`，无 `PTE_W`），防止用户程序篡改
- 页面在 `allocproc()` 时创建，在 `freeproc()` 时释放，与进程生命周期一致

### 任务二：Print a page table (vmprint)

**目标**：实现 `vmprint(pagetable_t)` 函数，以树形缩进格式打印页表。

**设计思路**：

1. 递归遍历三级页表
2. 仅打印有效的 PTE（`PTE_V` 置位）
3. 用 `" .."` 缩进表示层级深度
4. 系统调用 `sys_kpgtbl()` 调用此函数

**关键决策**：
- 参考已有的 `freewalk()` 函数的递归结构
- 非叶节点的 PTE 只作为中间页表指针，不需要 `PTE_R/W/X` 权限位

### 任务三：Superpages（2MB 大页）

**目标**：当 `sbrk()` 请求 ≥ 2MB 内存时，使用 2MB 超级页面代替 512 个普通 4KB 页面。

**设计思路**：

1. 在 `kalloc.c` 中预留几个 2MB 物理内存区域
2. 实现 `superalloc()` 和 `superfree()` 函数
3. 修改 `sys_sbrk()` 在满足条件时使用超级页面
4. 修改 `uvmcopy()` 支持超级页面的 fork
5. 修改 `uvmunmap()` 支持超级页面的取消映射

**关键决策**：
- 2MB 超级页面 = 2MB 对齐的物理内存 + L2 级别的 PTE 直接映射（跳过 L1 和 L0）
- PTE 中设置 `PTE_R | PTE_W | PTE_X | PTE_U | PTE_V`，但 **不设置** `PTE_PS`（RISC-V 硬件超级页面标志）——xv6 的超级页面由软件模拟
- 处理部分释放时需要"降级"超级页面为普通页面

---

## 关键代码解析

### 任务一：ugetpid

#### kernel/memlayout.h — 定义 USYSCALL 地址

```c
// 用户空间和内核共享的页面，用于加速系统调用
#define USYSCALL (TRAPFRAME - PGSIZE)

struct usyscall {
  int pid;  // 进程 ID
};
```

#### kernel/proc.h — 在 proc 结构体中添加字段

```c
struct proc {
  // ... 已有字段 ...
  struct usyscall *usyscall;  // 指向共享页面的内核虚拟地址
};
```

#### kernel/proc.c — allocproc() 中分配和映射

```c
static struct proc*
allocproc(void)
{
  struct proc *p;
  // ... 已有代码 ...

  // 分配 usyscall 页面
  if((p->usyscall = (struct usyscall *)kalloc()) == 0){
    freeproc(p);
    release(&p->lock);
    return 0;
  }
  // 初始化 pid
  p->usyscall->pid = p->pid;

  // 将 usyscall 页面映射到用户页表的 USYSCALL 地址
  if(mappages(p->pagetable, USYSCALL, PGSIZE,
              (uint64)p->usyscall, PTE_R | PTE_U) != 0){
    kfree((void*)p->usyscall);
    freeproc(p);
    release(&p->lock);
    return 0;
  }

  // ... 已有代码 ...
}
```

#### kernel/proc.c — freeproc() 中释放

```c
static void
freeproc(struct proc *p)
{
  // ... 已有代码 ...
  if(p->usyscall)
    kfree((void*)p->usyscall);
  p->usyscall = 0;
  // ...
}
```

#### kernel/exec.c — 释放旧页表时取消映射

在 `exec()` 中释放旧用户页表时，需要取消 USYSCALL 的映射：

```c
uvmunmap(pagetable, USYSCALL, 1, 0);  // 0 = 不释放物理页（由 freeproc 释放）
```

### 任务二：vmprint

#### kernel/vm.c — vmprint 实现

```c
void
vmprint(pagetable_t pagetable)
{
  printf("page table %p\n", pagetable);
  _vmprint(pagetable, 1);
}

// 递归辅助函数
void
_vmprint(pagetable_t pagetable, int level)
{
  for(int i = 0; i < 512; i++){
    pte_t pte = pagetable[i];
    if(pte & PTE_V){  // 仅打印有效 PTE
      uint64 pa = PTE2PA(pte);
      printf("%s%d: pte %p pa %p\n",
             " ..", i, pte, pa);  // 简化缩进
      // 如果不是叶节点（没有 R/W/X 权限），递归打印下一级
      if((pte & (PTE_R|PTE_W|PTE_X)) == 0){
        _vmprint((pagetable_t)pa, level + 1);
      }
    }
  }
}
```

#### 输出格式示例

```
page table 0x0000000087f22000
 ..0: pte 0x0000000021fc7801 pa 0x0000000087f1e000
 .. ..0: pte 0x0000000021fc7401 pa 0x0000000087f1d000
 .. .. ..0: pte 0x0000000021fc7001 pa 0x0000000087f1c000
 .. .. ..1: pte 0x0000000021fc6c01 pa 0x0000000087f1b000
 .. .. ..2: pte 0x0000000021fc6801 pa 0x0000000087f1a000
 ..255: pte 0x0000000021fc5801 pa 0x0000000087f16000
 .. ..255: pte 0x0000000021fc5401 pa 0x0000000087f15000
 .. .. ..254: pte 0x0000000021fc5001 pa 0x0000000087f14000
 .. .. ..255: pte 0x0000000021fc4c01 pa 0x0000000087f13000
```

### 任务三：Superpages

#### kernel/kalloc.c — 超级页面分配

```c
// 超级页面数量
#define NSUPER 4

// 超级页面内存区域（2MB 对齐）
struct superpage {
  int used;           // 是否已被分配
  uint64 pa;          // 物理地址（2MB 对齐）
};

struct superpage superpages[NSUPER];

// 在 kinit() 中初始化超级页面区域
void
superinit(void)
{
  for(int i = 0; i < NSUPER; i++){
    superpages[i].used = 0;
    // 从可用内存中分配 2MB 对齐的区域
    // 需要修改 kinit 中的内存初始化逻辑
  }
}

// 分配一个 2MB 超级页面
char*
superalloc(void)
{
  for(int i = 0; i < NSUPER; i++){
    if(!superpages[i].used){
      superpages[i].used = 1;
      return (char*)superpages[i].pa;
    }
  }
  return 0;  // 没有可用的超级页面
}

// 释放一个 2MB 超级页面
void
superfree(char *pa)
{
  for(int i = 0; i < NSUPER; i++){
    if(superpages[i].pa == (uint64)pa){
      superpages[i].used = 0;
      return;
    }
  }
}
```

#### kernel/vm.c — 超级页面映射

```c
// 将 2MB 超级页面映射到页表的 L2 级别
// 跳过 L1 和 L0 页表，直接在 L2 的 PTE 中指向物理页
int
supermappages(pagetable_t pagetable, uint64 va, uint64 pa, int perm)
{
  // va 必须 2MB 对齐
  if(va % SUPERPGSIZE != 0)
    return -1;

  // 在 L2 页表中找到对应 PTE
  pte_t *pte;
  pagetable_t pt = pagetable;
  for(int level = 2; level > 0; level--){
    pte = &pt[PX(level, va)];
    if(*pte & PTE_V){
      pt = (pagetable_t)PTE2PA(*pte);
    } else {
      return -1;  // 中间页表不存在
    }
  }

  // 在 L1 页表中设置超级页面映射
  pte = &pt[PX(0, va)];
  if(*pte & PTE_V)
    return -1;  // 已映射

  *pte = PA2PTE(pa) | perm | PTE_V;
  return 0;
}
```

#### kernel/proc.c — uvmcopy 支持

```c
int
uvmcopy(pagetable_t old, pagetable_t new, uint64 sz)
{
  pte_t *pte;
  uint64 pa, i;
  uint flags;
  char *mem;

  for(i = 0; i < sz; i += PGSIZE){
    if((pte = walk(old, i, 0)) == 0)
      panic("uvmcopy: pte should exist");
    if((*pte & PTE_V) == 0)
      panic("uvmcopy: page not present");
    pa = PTE2PA(*pte);
    flags = PTE_FLAGS(*pte);

    // 检查是否是超级页面
    if(*pte & PTE_PS){
      // 超级页面：分配新的超级页面并复制
      char *sp;
      if((sp = superalloc()) == 0)
        goto err;
      memmove(sp, (char*)pa, SUPERPGSIZE);
      if(supermappages(new, i, (uint64)sp, flags) != 0){
        superfree(sp);
        goto err;
      }
      i += SUPERPGSIZE - PGSIZE;  // 跳过超级页面覆盖的范围
    } else {
      // 普通页面
      if((mem = kalloc()) == 0)
        goto err;
      memmove(mem, (char*)pa, PGSIZE);
      if(mappages(new, i, PGSIZE, (uint64)mem, flags) != 0){
        kfree(mem);
        goto err;
      }
    }
  }
  return 0;

err:
  uvmunmap(new, 0, i / PGSIZE, 1);
  return -1;
}
```

---

## 调试技巧

### 常见坑点

1. **USYSCALL 映射权限错误**：必须设为 `PTE_R | PTE_U`（只读 + 用户可访问），如果加了 `PTE_W` 会导致安全漏洞，缺少 `PTE_U` 会导致用户态访问触发 page fault。

2. **忘记在 exec() 中取消 USYSCALL 映射**：`exec()` 创建新页表时必须 `uvmunmap(USYSCALL)`，否则旧的映射会泄露。

3. **vmprint 缩进格式不对**：严格按照 `" .."` (空格+两个点) 的格式，每个层级多一组 `" .."`。

4. **vmprint 死循环**：别忘了检查 `(pte & (PTE_R|PTE_W|PTE_X)) == 0` 来判断是否需要递归。如果叶 PTE 也有 R/W/X 位为 0 的情况，会导致误判。

5. **超级页面对齐问题**：2MB 超级页面要求虚拟地址和物理地址都 2MB 对齐。`sbrk()` 返回的地址可能不对齐，需要先填充普通页面直到对齐。

6. **超级页面降级**：当部分释放超级页面中的内存时，需要将超级页面"降级"为 512 个普通页面，再释放不需要的部分。这是本实验最复杂的部分。

### 调试方法

- **打印页表**：在关键位置调用 `vmprint(p->pagetable)` 检查映射
- **检查 PTE 标志**：使用 `PTE_FLAGS()` 宏提取标志位
- **GDB 断点**：在 `usertrap()` 中设断点，检查 page fault 时的虚拟地址和 PTE

---

## 测试验证

### 运行测试

```bash
# 切换到 pgtbl 分支
git checkout pgtbl
make clean
make qemu
```

在 xv6 shell 中：

```bash
$ pgtbltest
```

### 评分脚本

```bash
# 在宿主机中运行
./grade-lab-pgtbl ugetpid
./grade-lab-pgtbl vmprint
./grade-lab-pgtbl superpg
./grade-lab-pgtbl
```

### 预期输出

**ugetpid 测试**：
```
ugetpid_test starting...
ugetpid_test: OK
```

**vmprint 测试**：
```
vmprint test: OK
```

**superpages 测试**：
```
superpg_test starting...
superpg_fork test: OK
superpg_free test: OK
ALL PGTBL TESTS PASSED
```

### 完整测试

```bash
$ usertests -q
...
ALL TESTS PASSED
```

---

## 延伸思考

1. **哪些其他系统调用可以用共享页面加速？** 考虑 `getuid()`、`getppid()` 等只读信息查询。为什么 `gettimeofday()` 不适合？因为它需要内核更新时间戳。

2. **取消映射第 0 页的保护意义**：如果将用户地址 0 取消映射，空指针解引用会触发 page fault 而非静默读写。这在实际 OS 中是标准做法（如 Linux 的 `mmap_min_addr`）。

3. **超级页面对 TLB 的影响**：2MB 超级页面可以减少 TLB miss，因为一个 TLB 条目覆盖更大的地址范围。在 RISC-V 硬件中，`sfence.vma` 指令可以刷新特定地址的 TLB 条目。

4. **脏页面追踪**：PTE 的 `D` (Dirty) 位由硬件自动设置。可以实现一个系统调用遍历页表，返回所有脏页面的地址，用于增量 checkpoint 等场景。
