# 07 - Lab 7: Locks（锁与并发）

## 概述

本实验聚焦于 xv6 中的锁竞争问题，通过重构核心数据结构来减少锁争用，提升多核性能：

1. **Memory allocator（内存分配器）** — 用 per-CPU 空闲链表替代全局 kmem.lock
2. **Buffer cache（缓冲区缓存）** — 用哈希桶锁替代全局 bcache.lock

**实验分支**：`lock`

**初始化**：
```bash
git fetch
git checkout lock
make clean
make qemu
```

---

## 前置知识

### xv6 书章节

- **第 6 章：Locking** — 自旋锁、锁竞争、死锁预防

### 核心概念

#### 自旋锁与锁竞争

xv6 使用自旋锁（spinlock）保护共享数据。当一个 CPU 持有锁时，其他 CPU 必须自旋等待：

```c
struct spinlock {
  uint locked;       // 0 = 未锁定, 1 = 已锁定
  struct cpu *cpu;   // 持有该锁的 CPU
};
```

**锁竞争（Lock Contention）**：当多个 CPU 频繁争用同一把锁时，大部分时间花在自旋等待上，系统吞吐量下降。衡量指标是 `acquire()` 中的循环次数。

#### 减少锁竞争的策略

| 策略 | 原理 | 适用场景 |
|------|------|----------|
| Per-CPU 数据结构 | 每个 CPU 有独立数据，无需锁 | 数据可按 CPU 划分 |
| 细粒度锁 | 把一把大锁拆成多把小锁 | 数据可分区/分桶 |
| 读写锁 | 读不互斥，写互斥 | 读多写少 |
| 无锁数据结构 | 用原子操作替代锁 | 简单操作 |

本实验使用前两种策略。

#### 死锁预防

持有多把锁时，必须按固定顺序获取，否则可能死锁：

```
CPU 0: acquire(A) → acquire(B)  // 先 A 后 B
CPU 1: acquire(B) → acquire(A)  // 先 B 后 A → 死锁！
```

**规则**：所有代码路径必须按相同顺序获取锁。

---

## 实现思路

### 任务一：Memory Allocator（kalloc）

#### 问题分析

原始 xv6 使用单个 `kmem.lock` 保护全局空闲链表：

```c
struct {
  struct spinlock lock;
  struct run *freelist;
} kmem;
```

每个 `kalloc()` 和 `kfree()` 都要获取同一把锁。多核并发分配/释放内存时，锁竞争严重。

#### 解决方案：Per-CPU 空闲链表

给每个 CPU 维护独立的空闲链表，分配和释放优先操作本 CPU 的链表，无需锁：

```c
struct {
  struct spinlock lock;
  struct run *freelist;
} kmem[NCPU];  // 每个 CPU 一份
```

- **kfree()**：将页面释放到当前 CPU 的空闲链表
- **kalloc()**：从当前 CPU 的空闲链表分配；如果为空，从其他 CPU 偷页面

#### 代码实现

**修改 kfree()**：

```c
void
kfree(void *pa)
{
  struct run *r;

  if(((uint64)pa % PGSIZE) != 0 || (char*)pa < end || (uint64)pa >= PHYSTOP)
    panic("kfree");

  memset(pa, 1, PGSIZE);

  r = (struct run*)pa;

  // 获取当前 CPU 编号，释放到对应空闲链表
  push_off();  // 关中断，防止获取 CPU 编号期间被调度
  int cpu = cpuid();
  acquire(&kmem[cpu].lock);
  r->next = kmem[cpu].freelist;
  kmem[cpu].freelist = r;
  release(&kmem[cpu].lock);
  pop_off();
}
```

**关键点**：`push_off()` / `pop_off()` 保护 `cpuid()` 调用。`cpuid()` 的返回值在中断开启时可能变化，必须在关中断状态下获取。

**修改 kalloc()**：

```c
void*
kalloc(void)
{
  struct run *r;

  push_off();
  int cpu = cpuid();
  pop_off();

  acquire(&kmem[cpu].lock);
  r = kmem[cpu].freelist;
  if(r) {
    kmem[cpu].freelist = r->next;
    release(&kmem[cpu].lock);
  } else {
    // 当前 CPU 空闲链表为空，从其他 CPU 偷页面
    release(&kmem[cpu].lock);
    r = steal_page(cpu);
  }

  if(r)
    memset((char*)r, 5, PGSIZE);

  return (void*)r;
}
```

**偷页面（steal）实现**：

```c
struct run*
steal_page(int mycpu)
{
  struct run *r = 0;

  for(int c = 0; c < NCPU; c++) {
    if(c == mycpu) continue;
    acquire(&kmem[c].lock);
    if(kmem[c].freelist) {
      r = kmem[c].freelist;
      kmem[c].freelist = r->next;
      release(&kmem[c].lock);
      return r;
    }
    release(&kmem[c].lock);
  }
  return 0;  // 所有 CPU 都没有空闲页面
}
```

**核心洞察**：偷页面时需要获取其他 CPU 的锁，但这是低频操作（仅当本 CPU 空闲链表为空时），不会造成严重竞争。

---

### 任务二：Buffer Cache（bcache）

#### 问题分析

原始 xv6 使用单个 `bcache.lock` 保护整个缓冲区缓存：

```c
struct {
  struct spinlock lock;
  struct buf buf[NBUF];
  struct buf head;  // LRU 链表头
} bcache;
```

每个 `bread()` / `brelse()` 都要获取这把锁，锁竞争极其严重。

#### 为什么不能用 Per-CPU 方案？

与 kalloc 不同，buffer cache 必须全局可见——任何 CPU 都可能需要任何块。不能用 per-CPU 划分，但可以用哈希分桶，每个桶一把锁。

#### 解决方案：哈希桶 + per-bucket 锁

```c
#define NBUCKET 13

struct bucket {
  struct spinlock lock;
  struct buf head;  // 哈希桶链表头
};

struct {
  struct spinlock biglock;  // 用于驱逐时的全局操作
  struct buf buf[NBUF];
  struct bucket buckets[NBUCKET];
} bcache;
```

哈希函数：`blockno % NBUCKET`

**关键设计决策**：

1. **查找缓冲区**：只需获取对应桶的锁
2. **驱逐缓冲区**：当某桶没有可复用的 buf 时，需要从其他桶驱逐。此时可能需要获取多个桶的锁
3. **锁序规则**：驱逐时按桶编号从小到大获取锁，避免死锁

#### 代码实现

**修改 binit()**：

```c
void
binit(void)
{
  struct buf *b;

  initlock(&bcache.biglock, "bcache_big");

  for(int i = 0; i < NBUCKET; i++) {
    initlock(&bcache.buckets[i].lock, "bcache_bucket");
    bcache.buckets[i].head.next = 0;
  }

  // 将所有 buf 分配到对应的哈希桶
  for(b = bcache.buf; b < bcache.buf+NBUF; b++) {
    int bucket = (b - bcache.buf) % NBUCKET;  // 初始分配
    b->next = bcache.buckets[bucket].head.next;
    bcache.buckets[bucket].head.next = b;
  }
}
```

**修改 bget()**：

```c
static struct buf*
bget(uint dev, uint blockno)
{
  struct buf *b;
  int bucket = blockno % NBUCKET;

  // 第一步：在目标桶中查找是否已缓存
  acquire(&bcache.buckets[bucket].lock);
  for(b = bcache.buckets[bucket].head.next; b; b = b->next) {
    if(b->dev == dev && b->blockno == blockno) {
      b->refcnt++;
      release(&bcache.buckets[bucket].lock);
      acquiresleep(&b->lock);
      return b;
    }
  }
  release(&bcache.buckets[bucket].lock);

  // 第二步：未缓存，查找可复用的 buf（refcnt == 0）
  acquire(&bcache.biglock);

  // 再次检查目标桶（可能被其他进程缓存了）
  acquire(&bcache.buckets[bucket].lock);
  for(b = bcache.buckets[bucket].head.next; b; b = b->next) {
    if(b->dev == dev && b->blockno == blockno) {
      b->refcnt++;
      release(&bcache.buckets[bucket].lock);
      release(&bcache.biglock);
      acquiresleep(&b->lock);
      return b;
    }
  }

  // 第三步：驱逐——先在目标桶找未使用的 buf
  for(b = bcache.buckets[bucket].head.next; b; b = b->next) {
    if(b->refcnt == 0) {
      b->dev = dev;
      b->blockno = blockno;
      b->valid = 0;
      b->refcnt = 1;
      release(&bcache.buckets[bucket].lock);
      release(&bcache.biglock);
      acquiresleep(&b->lock);
      return b;
    }
  }

  // 第四步：从其他桶偷取未使用的 buf
  for(int i = 0; i < NBUCKET; i++) {
    if(i == bucket) continue;
    acquire(&bcache.buckets[i].lock);
    for(b = bcache.buckets[i].head.next; b; b = b->next) {
      if(b->refcnt == 0) {
        // 从原桶中移除
        remove_from_bucket(i, b);
        release(&bcache.buckets[i].lock);

        // 添加到目标桶
        add_to_bucket(bucket, b);
        b->dev = dev;
        b->blockno = blockno;
        b->valid = 0;
        b->refcnt = 1;

        release(&bcache.buckets[bucket].lock);
        release(&bcache.biglock);
        acquiresleep(&b->lock);
        return b;
      }
    }
    release(&bcache.buckets[i].lock);
  }

  panic("bget: no buffers");
}
```

**重要：双重检查**。获取 `biglock` 后再次查找目标桶，因为从第一次释放桶锁到获取 `biglock` 之间，其他进程可能已经缓存了该块。

**修改 brelse()**：

```c
void
brelse(struct buf *b)
{
  if(!holdingsleep(&b->lock))
    panic("brelse");

  releasesleep(&b->lock);

  int bucket = b->blockno % NBUCKET;

  acquire(&bcache.buckets[bucket].lock);
  b->refcnt--;
  if(b->refcnt == 0) {
    // 移到桶链表头部（LRU）
    remove_from_bucket(bucket, b);
    add_to_bucket(bucket, b);
  }
  release(&bcache.buckets[bucket].lock);
}
```

#### 锁序与死锁

偷取 buf 时可能需要同时持有多个桶锁。必须按固定顺序获取：

```c
// 正确：按桶编号从小到大
acquire(&bcache.buckets[0].lock);
acquire(&bcache.buckets[3].lock);

// 错误：不同代码路径可能按不同顺序
acquire(&bcache.buckets[3].lock);  // 如果另一个 CPU 先获取 bucket[0]...
acquire(&bcache.buckets[0].lock);  // 死锁！
```

实际实现中，`biglock` 保证了驱逐操作的串行化，简化了锁序问题。但如果你不用 `biglock`，就必须严格遵守锁序。

---

## 关键代码解析

### kalloc 初始化

```c
void
kinit()
{
  for(int i = 0; i < NCPU; i++) {
    initlock(&kmem[i].lock, "kmem");
    kmem[i].freelist = 0;
  }
  freerange(end, (void*)PHYSTOP);
}
```

注意 `freerange()` 中所有页面都会释放到 `cpuid()` 对应的链表，但此时只有 CPU 0 在运行，所以所有页面初始都在 CPU 0 的链表上。其他 CPU 第一次 `kalloc()` 时会触发偷页面。

### 链表操作辅助函数

```c
// 从桶中移除 buf
void
remove_from_bucket(int bucket, struct buf *b)
{
  struct buf *prev = &bcache.buckets[bucket].head;
  while(prev->next != b) {
    prev = prev->next;
  }
  prev->next = b->next;
  b->next = 0;
}

// 将 buf 插入桶头部
void
add_to_bucket(int bucket, struct buf *b)
{
  b->next = bcache.buckets[bucket].head.next;
  bcache.buckets[bucket].head.next = b;
}
```

### bpin / bunpin

```c
void
bpin(struct buf *b)
{
  int bucket = b->blockno % NBUCKET;
  acquire(&bcache.buckets[bucket].lock);
  b->refcnt++;
  release(&bcache.buckets[bucket].lock);
}

void
bunpin(struct buf *b)
{
  int bucket = b->blockno % NBUCKET;
  acquire(&bcache.buckets[bucket].lock);
  b->refcnt--;
  release(&bcache.buckets[bucket].lock);
}
```

---

## 调试技巧

### 常见坑点

1. **cpuid() 在中断开启时不安全**：`kfree()` 中如果不 `push_off()`，`cpuid()` 返回的 CPU 编号可能在中断后被改变。必须关中断保护。

2. **偷页面时忘记释放锁**：遍历其他 CPU 的空闲链表时，即使没找到可偷的页面，也要释放锁。

3. **bget 双重检查遗漏**：获取 `biglock` 后必须重新查找目标桶，否则可能返回同一块的多个 buf，导致数据不一致。

4. **桶锁和 sleep-lock 交互**：`bget()` 在持有桶锁时不能调用 `acquiresleep()`（sleep-lock 可能让出 CPU）。应该先释放桶锁，再获取 sleep-lock。

5. **buf 移动时忘记更新桶链表**：偷取 buf 时，必须从原桶中移除并插入目标桶。如果只在目标桶中插入但不从原桶移除，同一 buf 会出现在两个桶中。

6. **哈希桶数量选择**：NBUCKET 应该是质数，减少哈希冲突。13 是一个不错的选择。

7. **brelse 中的桶计算**：`brelse()` 必须用 `b->blockno % NBUCKET` 计算桶编号，不能用旧的 dev 计算。

### 调试方法

- **统计锁竞争**：在 `acquire()` 中添加计数器，统计每把锁的自旋次数
- **打印桶状态**：遍历所有桶，打印每个桶的 buf 数量和 refcnt
- **使用 `bttest`**：并发测试 buffer cache，运行 `bcachetest`
- **检查锁序**：在 `acquire()` 中添加检查，确认当前 CPU 不持有编号更大的桶锁

---

## 测试验证

### 测试内存分配器

```bash
$ kalloctest
```

预期输出：`kmem` 锁的竞争次数应该大幅减少（接近 0）。

### 测试缓冲区缓存

```bash
$ bcachetest
```

预期输出：`bcache` 锁的竞争次数应该大幅减少，`bcache.bucket` 锁的竞争次数应远小于原始 `bcache` 锁。

### 评分脚本

```bash
./grade-lab-lock
```

### 性能对比

| 指标 | 原始 xv6 | 优化后 |
|------|----------|--------|
| kmem 锁竞争 | 高 | 接近 0 |
| bcache 锁竞争 | 高 | 分散到各桶 |
| 多核 kalloc 吞吐 | 低 | 高 |
| 多核 bread 吞吐 | 低 | 高 |

---

## 延伸思考

1. **RCU（Read-Copy-Update）**：Linux 内核中使用 RCU 实现读端无锁的并发数据结构。读者不需要获取任何锁，写者通过复制+原子替换来更新数据，旧版本在所有读者离开后回收。

2. **Per-CPU 变量**：Linux 大量使用 per-CPU 变量（如 `percpu_counter`、`this_cpu_ptr`）消除锁竞争。这与本实验 kalloc 的思路一致。

3. **分段锁（Striped Lock）**：本实验 bcache 的哈希桶锁就是分段锁的一种实现。ConcurrentHashMap 也使用了类似设计。

4. **锁的粒度权衡**：更细粒度的锁减少竞争但增加复杂度和内存开销。实际系统中需要在性能和代码可维护性之间找到平衡。

5. **MCS 锁**：自旋锁在 NUMA 架构上可能导致缓存行乒乓（cache line ping-pong）。MCS 锁让每个等待者自旋在自己的本地变量上，减少了总线流量。
