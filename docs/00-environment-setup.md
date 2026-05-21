# 00 - 环境搭建指南

## 概述

MIT 6.S081 (6.1810) 是一门基于 RISC-V 架构的操作系统工程课程，使用 xv6 教学操作系统完成一系列内核实验。本文档指导你在 Windows 环境下通过 WSL2 搭建完整的开发环境。

---

## 前置知识

- 基本的 Linux 命令行操作
- Git 版本控制基础
- 了解虚拟化概念（WSL2 基于 Hyper-V 轻量级虚拟机）

---

## 第一步：安装 WSL2 + Ubuntu

### 1.1 启用 WSL2

在 **管理员权限** 的 PowerShell 中执行：

```powershell
wsl --install -d Ubuntu-22.04
```

安装完成后重启计算机。首次启动时设置用户名和密码。

### 1.2 验证 WSL2 版本

```bash
wsl -l -v
```

确保 VERSION 列显示 `2`。如果显示 `1`，执行：

```powershell
wsl --set-default-version 2
wsl --set-version Ubuntu-22.04 2
```

### 1.3 更新系统

```bash
sudo apt update && sudo apt upgrade -y
```

---

## 第二步：安装 RISC-V 工具链

### 2.1 安装编译工具链

```bash
sudo apt install -y gcc-riscv64-unknown-elf gdb-multiarch
```

> **注意**：某些教程使用 `riscv64-linux-gnu-gcc`，但 xv6 需要的是裸机工具链 `riscv64-unknown-elf-gcc`。如果 `apt` 找不到该包，可从源码编译：

```bash
# 从源码安装（备用方案，耗时约 30-60 分钟）
git clone https://github.com/riscv/riscv-gnu-toolchain
cd riscv-gnu-toolchain
./configure --prefix=/opt/riscv
sudo make -j$(nproc)
```

然后将 `/opt/riscv/bin` 加入 PATH：

```bash
echo 'export PATH=$PATH:/opt/riscv/bin' >> ~/.bashrc
source ~/.bashrc
```

### 2.2 验证安装

```bash
riscv64-unknown-elf-gcc --version
```

应输出类似：

```
riscv64-unknown-elf-gcc (GCC) 12.x.x
```

---

## 第三步：安装 QEMU

xv6 使用 QEMU 的 RISC-V 64 位系统模拟器运行。

```bash
sudo apt install -y qemu-system-misc
```

### 验证安装

```bash
qemu-system-riscv64 --version
```

> **版本注意**：如果 QEMU 版本 >= 7.1，可能需要额外的启动参数。xv6 2025 版本的 Makefile 通常已处理兼容性。如果遇到 `guest has not initialized the display` 错误，检查 QEMU 版本。

---

## 第四步：克隆并构建 xv6

### 4.1 克隆仓库

```bash
git clone git://g.csail.mit.edu/xv6-labs-2025
cd xv6-labs-2025
```

> **重要**：使用 MIT 提供的 `xv6-labs-2025` 仓库，不是原始的 `xv6` 仓库。labs 版本包含每个实验的分支和测试代码。

### 4.2 构建并运行

```bash
make qemu
```

首次构建需要编译所有内核和用户程序。成功后你会看到：

```
xv6 kernel is booting

hart 1 starting
hart 2 starting
init: starting sh
$
```

### 4.3 退出 QEMU

在 xv6 shell 中输入 `Ctrl+A`，然后按 `X`。

---

## 第五步：切换实验分支

每个实验都有独立的 Git 分支：

```bash
git fetch                           # 获取远程分支
git checkout syscall                # 切换到 Lab 2 分支
make clean                          # 清理旧构建
make qemu                           # 重新构建并运行
```

各实验分支名称：

| Lab | 分支名 |
|-----|--------|
| Lab 2 | `syscall` |
| Lab 3 | `pgtbl` |
| Lab 4 | `traps` |
| Lab 5 | `cow` |
| Lab 6 | `net` |
| Lab 7 | `lock` |
| Lab 8 | `fs` |
| Lab 9 | `mmap` |

---

## 第六步：配置 GDB 调试

### 6.1 启动调试模式

终端 1（启动 QEMU，等待 GDB 连接）：

```bash
make CPUS=1 qemu-gdb
```

终端 2（启动 GDB）：

```bash
gdb-multiarch kernel/kernel
```

### 6.2 常用 GDB 命令

```
(gdb) break main          # 在 main 函数设置断点
(gdb) continue            # 继续执行
(gdb) info registers      # 查看寄存器
(gdb) x/10i $pc           # 查看当前 PC 处的汇编指令
(gdb) print p             # 打印变量 p 的值
(gdb) backtrace           # 查看调用栈
```

### 6.3 创建 .gdbinit 配置

```bash
cat > .gdbinit << 'EOF'
set architecture riscv:rv64
target remote 127.0.0.1:26000
set disassemble-next-line auto
set print asm-demangle on
EOF
```

---

## 第七步：运行测试

每个实验都有评分脚本：

```bash
# 运行特定实验的评分测试
make grade

# 运行特定的测试用例
./grade-lab-syscall trace
./grade-lab-pgtbl ugetpid
./grade-lab-traps alarm
```

---

## 常见问题排查

### Q1: `riscv64-unknown-elf-gcc: command not found`

```bash
sudo apt install gcc-riscv64-unknown-elf
# 或者从源码编译后添加到 PATH
```

### Q2: QEMU 启动后卡住无输出

- 确保 QEMU 版本兼容：`qemu-system-riscv64 --version`
- 尝试限制 CPU 数：`make CPUS=1 qemu`
- 检查是否缺少 OpenSBI 固件

### Q3: `make qemu` 报错 `ld: cannot find -lc`

安装缺失的 32 位库支持：

```bash
sudo apt install -y gcc-riscv64-unknown-elf
```

### Q4: WSL2 文件系统性能差

- 将项目放在 Linux 文件系统内（`~/xv6-labs-2025`），而不是 Windows 挂载路径（`/mnt/c/`）
- Linux 原生文件系统 I/O 性能远优于跨文件系统访问

### Q5: `gdb-multiarch` 连接不上 QEMU

- 确保先运行 `make qemu-gdb`，再启动 GDB
- 检查端口 26000 是否被占用：`lsof -i :26000`
- 在 `.gdbinit` 中确认 `target remote 127.0.0.1:26000`

---

## 延伸思考

1. **为什么选择 RISC-V 而不是 x86？** RISC-V 指令集简洁规整，适合教学，避免了 x86 历史包袱带来的复杂性。
2. **WSL2 vs 虚拟机 vs Docker？** WSL2 提供了接近原生 Linux 的体验，且与 Windows 集成最好；VMware/VirtualBox 更灵活但资源开销大；Docker 不适合内核开发。
3. **如何提高调试效率？** 熟练掌握 GDB 的条件断点、观察点和脚本功能，可以大幅减少调试时间。
