# 08 - Lab 8: File System（文件系统）

## 概述

本实验扩展 xv6 的文件系统，实现两个功能：

1. **Large files（大文件支持）** — 添加双重间接块，将最大文件从 ~14KB 扩展到 ~11MB
2. **Symbolic links（符号链接）** — 实现 `symlink` 系统调用和符号链接解析

**实验分支**：`fs`

**初始化**：
```bash
git fetch
git checkout fs
make clean
make qemu
```

---

## 前置知识

### xv6 书章节

- **第 7 章：File system** — inode 结构、目录、文件系统布局

### 核心概念

#### Inode 结构与块寻址

xv6 的 inode 使用混合索引块寻址：

```
inode 数据块寻址:
┌─────────────────────────────────────────────┐
│ 直接块: [0] [1] [2] ... [NDIRECT-1]        │  直接指向数据块
│ 间接块: [NDIRECT]                           │  指向间接块 → 数据块
│ 双重间接块: [NDIRECT+1]                     │  指向间接块 → 间接块 → 数据块
└─────────────────────────────────────────────┘
```

**块寻址层次**：

```
双重间接块 ──→ 间接块 ──→ 数据块
     │              │
     │              └──→ 数据块
     │              └──→ ... (BSIZE/4 个)
     │
     └──→ 间接块 ──→ 数据块
              │
              └──→ ... (BSIZE/4 个)
```

每个块 1024 字节（BSIZE），块号占 4 字节（uint），所以每个间接块可存 `1024/4 = 256` 个块号。

#### On-disk vs In-memory Inode

```c
// On-disk inode (fs.h: dinode)
struct dinode {
  short type;          // 文件类型: 0, T_FILE, T_DIR, T_DEV
  short major;         // 设备号 (T_DEV)
  short minor;         // 设备号 (T_DEV)
  short nlink;         // 硬链接数
  uint size;           // 文件大小（字节）
  uint addrs[NDIRECT+1+1]; // 数据块地址: NDIRECT + 间接 + 双重间接
};

// In-memory inode (file.h: inode)
struct inode {
  uint dev;
  uint inum;
  int refcnt;          // 引用计数
  struct sleeplock lock;
  short type;
  short major, minor;
  short nlink;
  uint size;
  uint addrs[NDIRECT+1+1];
};
```

#### 符号链接 vs 硬链接

| 特性 | 硬链接 | 符号链接 |
|------|--------|----------|
| 指向 | inode 编号 | 路径字符串 |
| 跨文件系统 | 否 | 是 |
| 指向被删除的文件 | 仍可访问 | 悬空链接（dangling） |
| 创建 | `link()` | `symlink()` |
| 解析时机 | 创建时 | 访问时 |
| 独立 inode | 否（共享） | 是 |

#### 目录项结构

```c
struct dirent {
  ushort inum;       // inode 编号 (0 表示空)
  char name[DIRSIZ]; // 文件名 (最多 14 字符)
};
```

---

## 实现思路

### 任务一：Large Files（双重间接块）

#### 问题分析

原始 xv6 的 inode 有 `NDIRECT=12` 个直接块和 1 个间接块：

```
最大文件大小 = NDIRECT + NINDIRECT
             = 12 + 256
             = 268 块
             = 268 × 1024
             = 274,432 字节 ≈ 268KB
```

（注意：实验描述说的是 ~14KB，那是因为原始 NDIRECT=12 加上 NINDIRECT=256/4=...，但实际 xv6 的 NDIRECT=12，NINDIRECT=BSIZE/sizeof(uint)=256，所以是 268 块。具体值取决于实验版本。）

#### 解决方案

牺牲一个直接块，换取一个双重间接块：

```c
// 修改前
#define NDIRECT 12
#define NINDIRECT (BSIZE / sizeof(uint))
#define MAXFILE (NDIRECT + NINDIRECT)

// 修改后
#define NDIRECT 11
#define NINDIRECT (BSIZE / sizeof(uint))
#define NDINDIRECT (NINDIRECT * NINDIRECT)  // 256 * 256 = 65536
#define MAXFILE (NDIRECT + NINDIRECT + NDINDIRECT)
```

新的最大文件大小：

```
= 11 + 256 + 65536
= 65803 块
= 65803 × 1024
= 67,382,272 字节 ≈ 64.2MB
```

#### 代码实现

**修改 bmap()** — 块地址映射：

```c
static uint
bmap(struct inode *ip, uint bn)
{
  uint addr, *a;
  struct buf *bp;

  if(bn < NDIRECT) {
    // 直接块
    if((addr = ip->addrs[bn]) == 0)
      ip->addrs[bn] = addr = balloc(ip->dev);
    return addr;
  }
  bn -= NDIRECT;

  if(bn < NINDIRECT) {
    // 间接块
    if((addr = ip->addrs[NDIRECT]) == 0)
      ip->addrs[NDIRECT] = addr = balloc(ip->dev);
    bp = bread(ip->dev, addr);
    a = (uint*)bp->data;
    if((addr = a[bn]) == 0) {
      a[bn] = addr = balloc(ip->dev);
      log_write(bp);
    }
    brelse(bp);
    return addr;
  }
  bn -= NINDIRECT;

  // 双重间接块
  if(bn < NDINDIRECT) {
    // 第一层：双重间接块 → 间接块
    if((addr = ip->addrs[NDIRECT+1]) == 0)
      ip->addrs[NDIRECT+1] = addr = balloc(ip->dev);
    bp = bread(ip->dev, addr);
    a = (uint*)bp->data;
    uint indirect_idx = bn / NINDIRECT;
    if((addr = a[indirect_idx]) == 0) {
      a[indirect_idx] = addr = balloc(ip->dev);
      log_write(bp);
    }
    brelse(bp);

    // 第二层：间接块 → 数据块
    bp = bread(ip->dev, addr);
    a = (uint*)bp->data;
    uint direct_idx = bn % NINDIRECT;
    if((addr = a[direct_idx]) == 0) {
      a[direct_idx] = addr = balloc(ip->dev);
      log_write(bp);
    }
    brelse(bp);
    return addr;
  }

  panic("bmap: out of range");
}
```

**修改 itrunc()** — 释放 inode 的所有数据块：

```c
void
itrunc(struct inode *ip)
{
  int i, j;
  struct buf *bp;
  uint *a;

  // 释放直接块
  for(i = 0; i < NDIRECT; i++) {
    if(ip->addrs[i]) {
      bfree(ip->dev, ip->addrs[i]);
      ip->addrs[i] = 0;
    }
  }

  // 释放间接块
  if(ip->addrs[NDIRECT]) {
    bp = bread(ip->dev, ip->addrs[NDIRECT]);
    a = (uint*)bp->data;
    for(j = 0; j < NINDIRECT; j++) {
      if(a[j])
        bfree(ip->dev, a[j]);
    }
    brelse(bp);
    bfree(ip->dev, ip->addrs[NDIRECT]);
    ip->addrs[NDIRECT] = 0;
  }

  // 释放双重间接块
  if(ip->addrs[NDIRECT+1]) {
    bp = bread(ip->dev, ip->addrs[NDIRECT+1]);
    a = (uint*)bp->data;
    for(j = 0; j < NINDIRECT; j++) {
      if(a[j]) {
        struct buf *bp2 = bread(ip->dev, a[j]);
        uint *a2 = (uint*)bp2->data;
        for(int k = 0; k < NINDIRECT; k++) {
          if(a2[k])
            bfree(ip->dev, a2[k]);
        }
        brelse(bp2);
        bfree(ip->dev, a[j]);
      }
    }
    brelse(bp);
    bfree(ip->dev, ip->addrs[NDIRECT+1]);
    ip->addrs[NDIRECT+1] = 0;
  }

  ip->size = 0;
  iupdate(ip);
}
```

**核心洞察**：双重间接块是一棵两层树。`bmap()` 逐层解析，第一层找到间接块，第二层找到数据块。`itrunc()` 则需要递归释放所有层级。

---

### 任务二：Symbolic Links（符号链接）

#### 设计概述

符号链接是一个特殊文件（`T_SYMLINK`），其数据块存储目标路径字符串。当 `open()` 遇到符号链接时，自动解析到目标文件。

#### 步骤 1：定义 T_SYMLINK 和 O_NOFOLLOW

```c
// kernel/stat.h
#define T_SYMLINK 4   // 符号链接类型

// kernel/fcntl.h
#define O_NOFOLLOW 0x010  // 不跟随符号链接
```

#### 步骤 2：实现 sys_symlink()

```c
uint64
sys_symlink(void)
{
  char target[MAXPATH], path[MAXPATH];
  struct inode *ip;

  if(argstr(0, target, MAXPATH) < 0 || argstr(1, path, MAXPATH) < 0)
    return -1;

  begin_op();

  // 创建符号链接 inode
  ip = create(path, T_SYMLINK, 0, 0);
  if(ip == 0) {
    end_op();
    return -1;
  }

  // 将目标路径写入 inode 的数据块
  if(writei(ip, 0, (uint64)target, 0, strlen(target)) < 0) {
    iunlockput(ip);
    end_op();
    return -1;
  }

  iunlockput(ip);
  end_op();
  return 0;
}
```

#### 步骤 3：修改 sys_open() 解析符号链接

```c
uint64
sys_open(void)
{
  char path[MAXPATH];
  int fd, omode;
  struct file *f;
  struct inode *ip;

  if(argstr(0, path, MAXPATH) < 0 || argint(1, &omode) < 0)
    return -1;

  begin_op();

  if(omode & O_CREATE) {
    ip = create(path, T_FILE, 0, 0);
    if(ip == 0) {
      end_op();
      return -1;
    }
  } else {
    ip = namei(path);
    if(ip == 0) {
      end_op();
      return -1;
    }
    ilock(ip);

    // 解析符号链接
    if(ip->type == T_SYMLINK && !(omode & O_NOFOLLOW)) {
      char target[MAXPATH];
      int depth = 0;

      while(ip->type == T_SYMLINK) {
        if(depth >= 10) {
          // 循环链接检测
          iunlockput(ip);
          end_op();
          return -1;
        }
        // 读取目标路径
        if(readi(ip, 0, (uint64)target, 0, MAXPATH) < 0) {
          iunlockput(ip);
          end_op();
          return -1;
        }
        iunlockput(ip);

        // 解析目标路径
        ip = namei(target);
        if(ip == 0) {
          end_op();
          return -1;
        }
        ilock(ip);
        depth++;
      }
    }

    if(ip->type == T_DIR && omode != O_RDONLY) {
      iunlockput(ip);
      end_op();
      return -1;
    }
  }

  // ... 后续创建 file 结构和 fd 的代码不变
}
```

**核心洞察**：符号链接只是一个存储路径字符串的文件。真正的解析发生在 `open()` 时——循环读取目标路径，直到找到非符号链接的文件为止。

#### 步骤 4：添加系统调用声明

在 `kernel/syscall.h` 中：
```c
#define SYS_symlink 22
```

在 `kernel/syscall.c` 中：
```c
extern uint64 sys_symlink(void);
static uint64 (*syscalls[])(void) = {
  // ...
  [SYS_symlink] sys_symlink,
};
```

在 `user/usys.pl` 中：
```perl
entry("symlink");
```

在 `user/user.h` 中：
```c
int symlink(char *target, char *path);
```

---

## 关键代码解析

### bmap() 块号计算

给定逻辑块号 `bn`，如何确定它在哪一层：

```
bn = 0..10        → 直接块 addrs[bn]
bn = 11..266      → 间接块 addrs[11], 偏移 bn-11
bn = 267..65802   → 双重间接块 addrs[12]
                     第一层索引: (bn-267) / 256
                     第二层索引: (bn-267) % 256
```

### 最大文件大小计算

```
直接块:   NDIRECT = 11 块
间接块:   NINDIRECT = BSIZE/4 = 256 块
双重间接:  NDINDIRECT = 256 × 256 = 65536 块
总计:     11 + 256 + 65536 = 65803 块
         = 65803 × 1024 = 67,382,272 字节 ≈ 64.2 MB
```

### 符号链接的循环检测

```
a → b → c → a   (循环)
```

如果不检测循环，`open("a")` 会无限循环解析。解决方案是设置最大解析深度（如 10 次），超过则报错。

### 符号链接 vs namei()

`namei()` 函数在查找路径时不会解析符号链接——它只做路径遍历。符号链接的解析必须在 `open()` 中手动处理，因为需要控制解析行为（如 `O_NOFOLLOW`）。

---

## 调试技巧

### 常见坑点

1. **忘记修改 NDIRECT**：将 `NDIRECT` 从 12 改为 11，同时 `addrs` 数组大小要加 1（从 `NDIRECT+1` 变为 `NDIRECT+2`）。磁盘上的 `dinode` 也必须同步修改，否则磁盘格式不兼容。

2. **itrunc() 忘记释放双重间接块**：`itrunc()` 必须遍历双重间接块的两层间接块，释放所有数据块。漏掉任何一层都会导致磁盘块泄漏。

3. **bmap() 中 bn 的偏移计算错误**：每进入下一层都要从 `bn` 中减去上层的块数。计算错误会导致读写错误的块。

4. **symlink 目标路径读取失败**：`readi()` 的第二个参数为 0 表示用户空间地址为假（直接使用内核地址）。实际上对于内核空间的缓冲区，应使用 `readi(ip, 0, (uint64)target, 0, MAXPATH)`，其中第二个参数 0 表示这是内核地址。

5. **循环链接检测阈值**：设得太小可能无法解析合法的深层链接，设得太大会导致内核长时间无响应。10 次是一个合理的折中。

6. **O_NOFOLLOW 只影响最后一层**：`O_NOFOLLOW` 只阻止解析路径最后一个组件的符号链接。中间路径组件的符号链接仍然需要解析。例如 `open("a/b", O_NOFOLLOW)`，`a` 如果是符号链接仍然需要解析。

7. **修改后磁盘格式不兼容**：修改 `NDIRECT` 和 `addrs` 大小后，旧磁盘映像不再兼容。必须 `make clean` 重新构建。

### 调试方法

- **打印块号**：在 `bmap()` 中打印 `bn`、层号和分配的块号
- **检查文件大小**：用 `stat` 命令查看文件大小是否达到预期
- **测试符号链接循环**：创建 `a → b, b → a` 的循环链接，验证 `open` 是否正确报错
- **使用 bigfile 测试**：`bigfile` 测试程序会写入大量数据，验证双重间接块是否正常工作

---

## 测试验证

### 大文件测试

```bash
$ bigfile
```

预期：写入 65803 个块（约 64MB），成功后输出 OK。

### 符号链接测试

```bash
$ symlinktest
```

测试内容：
- 创建符号链接并读取目标文件
- `O_NOFOLLOW` 标志
- 循环链接检测
- 符号链接到符号链接

### 评分脚本

```bash
./grade-lab-fs
```

### 手动测试符号链接

```bash
$ echo hello > f1
$ symlink f1 f2
$ cat f2         # 应输出 "hello"
$ open f2 O_NOFOLLOW  # 应失败（f2 是符号链接）
```

---

## 延伸思考

1. **三次间接块**：Linux ext2 文件系统支持三次间接块，理论上支持更大的文件。但现代文件系统（ext4、XFS）使用_extent_替代间接块，用 B+ 树管理逻辑块到物理块的映射，效率更高。

2. **符号链接的缓存**：频繁解析符号链接会产生大量路径查找开销。Linux 使用 `dcache`（目录项缓存）加速路径解析，并缓存符号链接的目标。

3. **硬链接限制**：硬链接不能跨文件系统，因为 inode 编号只在同一文件系统内唯一。符号链接通过路径引用目标，可以跨文件系统。

4. **文件系统一致性**：xv6 使用日志（log）保证文件系统操作的一致性。修改 inode 大小和分配新块必须在同一个事务中，防止崩溃后出现不一致。

5. **块分配策略**：`balloc()` 线性搜索空闲块，效率低下。实际文件系统使用位图、B+ 树等数据结构快速定位空闲块。
