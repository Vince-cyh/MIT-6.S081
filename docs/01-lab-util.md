# MIT 6.S081 Lab 1: Unix 工具程序 (util)

## 概述

本 Lab 是 MIT 6.S081 的第一个实验，目标是在 xv6 操作系统中实现几个 Unix 风格的用户程序。通过编写这些程序，你将熟悉 xv6 的系统调用 API、文件描述符操作、进程管理（fork/exec/wait）以及目录遍历。

**难度**: ⭐（入门热身）

---

## 前置知识

### xv6 系统调用 API

xv6 提供了一组精简的 POSIX 风格系统调用，定义在 `user/user.h` 中：

| 系统调用 | 功能 | 原型 |
|---------|------|------|
| `fork()` | 创建子进程 | `int fork(void)` |
| `exit(int)` | 终止当前进程 | `int exit(int)` |
| `wait(int*)` | 等待子进程结束 | `int wait(int*)` |
| `exec(char*, char**)` | 执行新程序 | `int exec(const char*, char**)` |
| `open(char*, int)` | 打开文件 | `int open(const char*, int)` |
| `read(int, void*, int)` | 读文件 | `int read(int, void*, int)` |
| `write(int, const void*, int)` | 写文件 | `int write(int, const void*, int)` |
| `close(int)` | 关闭文件 | `int close(int)` |
| `pause(int)` | 睡眠指定 ticks | `int pause(int)` |
| `fstat(int, struct stat*)` | 获取文件信息 | `int fstat(int, struct stat*)` |

### 文件描述符

xv6 中每个进程最多打开 16 个文件（`NOFILE`），文件描述符 0/1/2 分别对应 stdin/stdout/stderr。

### 目录遍历

目录在 xv6 中就是包含 `struct dirent` 条目的文件：

```c
#define DIRSIZ 14
struct dirent {
  ushort inum;     // inode 编号，0 表示空条目
  char name[DIRSIZ]; // 文件名
};
```

通过 `open()` 打开目录，然后循环 `read()` 即可遍历目录条目。使用 `fstat()` 判断每个条目是文件还是目录。

### 用户栈大小

注意：本 Lab 编译时 `LAB_UTIL` 宏生效，用户栈大小为 **2 页**（8KB）而非默认的 1 页。这是为了支持 find 的递归调用。定义在 `kernel/param.h`：

```c
#ifdef LAB_UTIL
#define USERSTACK    2     // user stack pages
#else
#define USERSTACK    1     // user stack pages
#endif
```

---

## 实现思路

### 1. sleep — 睡眠程序

**目标**: 实现 `sleep <ticks>` 命令，暂停指定数量的时钟周期。

**思路**:
1. 检查参数个数，无参数时打印用法并退出
2. 用 `atoi()` 将参数转为整数
3. 调用 `pause()` 系统调用睡眠

**关键代码**:
```c
if(argc < 2){
  fprintf(2, "Usage: sleep <ticks>\n");
  exit(1);
}
pause(atoi(argv[1]));
```

**要点**:
- xv6 中 `pause()` 的参数是 ticks（时钟中断次数），1 tick ≈ 0.1 秒
- `atoi()` 在 `user/user.h` 中声明，定义在 `user/ulib.c`

---

### 2. sixfive — 数字过滤程序

**目标**: 从文件中提取所有 5 或 6 的倍数。

**分隔符**: `" -\r\t\n./,"` — 空格、横杠、回车、制表符、换行、句号、斜杠、逗号

**思路**:
1. 逐字符读取文件
2. 遇到分隔符时结束当前 token
3. 对每个 token 调用 `atoi()` 转为数字
4. 如果数字是 5 或 6 的倍数，输出

**关键代码**:
```c
char *seps = " -\r\t\n./,";

while((n = read(fd, buf, sizeof(buf))) > 0){
  for(int i = 0; i < n; i++){
    if(strchr(seps, buf[i]) != 0 || buf[i] == 0){
      // 结束 token，检查是否为 5 或 6 的倍数
      if(ti > 0){
        token[ti] = '\0';
        int num = atoi(token);
        if(num > 0 && (num % 5 == 0 || num % 6 == 0)){
          printf("%d\n", num);
        }
        ti = 0;
      }
    } else {
      token[ti++] = buf[i];
    }
  }
}
```

**要点**:
- `strchr()` 检查字符是否在分隔符集合中
- 注意处理文件末尾的最后一个 token（可能不以分隔符结尾）
- `atoi("06")` 返回 6，`6 % 6 == 0`，所以 "06" 会被输出为 6
- 支持多文件参数，依次处理

---

### 3. find — 递归文件查找

**目标**: 在目录树中递归查找指定名称的文件，支持 `-exec` 执行命令。

**语法**: `find <dir> <name> [-exec <cmd> ...]`

**思路**:
1. 打开目录，遍历所有 `dirent` 条目
2. 跳过 `.` 和 `..`（否则无限递归）
3. 文件名匹配时：有 `-exec` 则 fork+exec 执行命令，否则打印路径
4. 如果是子目录，递归调用 find

**关键代码 — 递归查找**:
```c
while(read(fd, &de, sizeof(de)) == sizeof(de)){
  if(de.inum == 0) continue;

  // 跳过 . 和 ..
  if(strcmp(de.name, ".") == 0 || strcmp(de.name, "..") == 0)
    continue;

  // 匹配文件名
  if(strcmp(de.name, name) == 0){
    printf("%s\n", buf);  // 或执行 -exec 命令
  }

  // 递归进入子目录
  if(st.type == T_DIR){
    find(buf, name, ecmd, eargs, eargc);
  }
}
```

**关键代码 — -exec 执行**:
```c
int pid = fork();
if(pid == 0){
  // 子进程：构建参数列表，最后一个参数是找到的文件路径
  char *args[MAXARG];
  int i;
  for(i = 0; i < eargc && i < MAXARG - 1; i++)
    args[i] = eargs[i];
  args[i] = buf;       // 文件路径作为最后一个参数
  args[i + 1] = 0;
  exec(ecmd, args);
  fprintf(2, "exec %s failed\n", ecmd);
  exit(1);
} else {
  wait(0);  // 父进程等待子进程完成
}
```

**要点**:
- 使用 `strcmp()` 比较字符串，**绝不能用 `==`**（`==` 比较的是指针地址）
- 路径拼接：`strcpy(buf, dir); p = buf + strlen(buf); *p++ = '/';`
- `MAXARG`（32）是 xv6 exec 的最大参数数，定义在 `kernel/param.h`
- fork 后子进程继承父进程的文件描述符

---

### 4. memdump — 内存格式化输出

**目标**: 按格式字符串将内存数据以指定格式输出。

**格式字符**:

| 格式 | 读取字节数 | 输出方式 |
|------|-----------|---------|
| `i` | 4 | 有符号 32 位整数（%d） |
| `I` | 4 | 无符号 32 位整数（%u） |
| `p` | 8 | 64 位十六进制（%lx） |
| `h` | 2 | 有符号 16 位整数（%d） |
| `H` | 2 | 无符号 16 位整数（%u） |
| `c` | 1 | ASCII 字符（%c） |
| `s` | 8 | 字符串指针（%s） |
| `S` | 剩余 | null 终止字符串（%s） |

**思路**:
1. 维护一个数据偏移量 `di`
2. 逐个处理格式字符，按格式读取对应大小的数据
3. 使用 `memmove()` 从 data 中安全地读取多字节数值（避免对齐问题）
4. 按格式输出并推进偏移量

**关键代码**:
```c
if(f == 'i'){
  int val;
  memmove(&val, data + di, 4);  // 安全拷贝，避免对齐问题
  printf("%d\n", val);
  di += 4;
} else if(f == 's'){
  char *ptr;
  memmove(&ptr, data + di, 8);  // 读取指针
  printf("%s\n", ptr);           // 解引用打印字符串
  di += 8;
} else if(f == 'S'){
  printf("%s\n", data + di);     // 直接打印剩余数据
  break;                         // S 消费所有剩余数据
}
```

**要点**:
- 使用 `memmove()` 而非直接强制类型转换（`*(int*)(data+di)`），因为 data 指针可能未对齐，直接转换在 RISC-V 上会触发异常
- `S` 格式消费剩余所有数据，之后不需要再处理
- RISC-V 是小端序，`memmove` 后整数值自动按小端解释

---

## 调试技巧

### 1. 编译运行
```bash
make clean && make qemu
```
在 xv6 shell 中测试你的程序。

### 2. 退出 QEMU
按 `Ctrl-a` 然后按 `x`。

### 3. 查看编译错误
```bash
make 2>&1 | less
```

### 4. 运行评分脚本
```bash
./grade-lab-util sleep      # 测试单个程序
./grade-lab-util find       # 测试 find
make grade                  # 运行所有测试
```

### 5. 常见错误

| 错误现象 | 原因 | 解决方法 |
|---------|------|---------|
| `exec failed` | 程序未加入 Makefile UPROGS | 在 Makefile 的 util section 添加 `$U/_xxx` |
| 递归爆栈 | find 未跳过 `.`/`..` | 添加 `strcmp(de.name, ".")` 和 `".."` 检查 |
| `strncmp` 不匹配 | 用 `==` 比较字符串 | 改用 `strcmp()` |
| 读取目录乱码 | 直接 read 为 char 而非 struct dirent | 使用 `struct dirent de; read(fd, &de, sizeof(de))` |

---

## 测试验证

Lab 1 的完整测试列表和预期结果：

| 测试 | 命令 | 预期输出 |
|------|------|---------|
| sleep 无参数 | `sleep` | 不崩溃 |
| sleep 返回 | `sleep; echo OK` | OK |
| sleep 系统调用 | `sleep 10` | 调用 sys_pause |
| sixfive 基本测试 | `sixfive sixfive.txt` | 5, 100, 18, 6 |
| sixfive README | `sixfive README` | 包含 6, 1810 等 |
| sixfive 多文件 | `sixfive sixfive.txt README` | 合并输出 |
| memdump 示例 | `memdump` | 各格式正确输出 |
| memdump 格式 | `echo abc... \| memdump ii` | 1684234849 等 |
| find 当前目录 | `find . xxx` | ./xxx |
| find 子目录 | `find dir xxx` | dir/xxx |
| find 递归 | `find . xxx` | 深层目录结果 |
| find -exec | `find . wc -exec echo` | ./wc |

---

## 延伸思考

1. **sleep 精度**: xv6 的 pause(ticks) 精度如何？1 tick 是多少毫秒？如果需要更精确的睡眠怎么办？
2. **sixfive 扩展**: 如果要支持负数、浮点数，实现需要怎么改？如果要支持正则匹配？
3. **find 优化**: 当前 find 是深度优先递归。如果目录层级很深，2 页栈够用吗？如何改为迭代实现？
4. **memdump 安全性**: memdump 直接读取内存，如果格式字符串与数据不匹配会怎样？如何做边界检查？
5. **xv6 vs Linux**: 这些程序在 Linux 上和 xv6 上的行为有什么不同？（提示：考虑信号、缓冲、错误处理）
