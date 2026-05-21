#include "types.h"
#include "riscv.h"
#include "defs.h"
#include "param.h"
#include "memlayout.h"
#include "spinlock.h"
#include "proc.h"
#include "vm.h"
#include "file.h"
#include "fcntl.h"

uint64
sys_exit(void)
{
  int n;
  argint(0, &n);
  kexit(n);
  return 0;  // not reached
}

uint64
sys_getpid(void)
{
  return myproc()->pid;
}

uint64
sys_fork(void)
{
  return kfork();
}

uint64
sys_wait(void)
{
  uint64 p;
  argaddr(0, &p);
  return kwait(p);
}

uint64
sys_sbrk(void)
{
  uint64 addr;
  int t;
  int n;

  argint(0, &n);
  argint(1, &t);
  addr = myproc()->sz;

  if(t == SBRK_EAGER || n < 0) {
    if(growproc(n) < 0) {
      return -1;
    }
  } else {
    // Lazily allocate memory for this process: increase its memory
    // size but don't allocate memory. If the processes uses the
    // memory, vmfault() will allocate it.
    if(addr + n < addr)
      return -1;
    myproc()->sz += n;
  }
  return addr;
}

uint64
sys_pause(void)
{
  int n;
  uint ticks0;

  argint(0, &n);
  if(n < 0)
    n = 0;
  acquire(&tickslock);
  ticks0 = ticks;
  while(ticks - ticks0 < n){
    if(killed(myproc())){
      release(&tickslock);
      return -1;
    }
    sleep(&ticks, &tickslock);
  }
  release(&tickslock);
  return 0;
}

uint64
sys_kill(void)
{
  int pid;

  argint(0, &pid);
  return kkill(pid);
}

// return how many clock tick interrupts have occurred
// since start.
uint64
sys_uptime(void)
{
  uint xticks;

  acquire(&tickslock);
  xticks = ticks;
  release(&tickslock);
  return xticks;
}

uint64
sys_mmap(void)
{
  uint64 addr;
  int length, prot, flags, fd;
  uint64 offset;

  argaddr(0, &addr);
  argint(1, &length);
  argint(2, &prot);
  argint(3, &flags);
  argint(4, &fd);
  argaddr(5, &offset);

  struct proc *p = myproc();

  if(fd < 0 || fd >= NOFILE || p->ofile[fd] == 0)
    return -1;

  struct file *f = p->ofile[fd];

  // Check permissions: if MAP_SHARED and PROT_WRITE, file must be writable
  if((flags & MAP_SHARED) && (prot & PROT_WRITE) && !f->writable)
    return -1;

  // Check if file is readable for PROT_READ
  if((prot & PROT_READ) && !f->readable)
    return -1;

  // Find a free VMA
  int i;
  for(i = 0; i < NVMA; i++) {
    if(!p->vmas[i].valid)
      break;
  }
  if(i >= NVMA)
    return -1;

  // Allocate address range (growing downward from next_vma_addr)
  uint64 vma_addr = p->next_vma_addr - length;
  vma_addr = PGROUNDDOWN(vma_addr);

  p->vmas[i].valid = 1;
  p->vmas[i].addr = vma_addr;
  p->vmas[i].length = length;
  p->vmas[i].prot = prot;
  p->vmas[i].flags = flags;
  p->vmas[i].f = f;
  p->vmas[i].offset = offset;
  filedup(f);

  p->next_vma_addr = vma_addr;

  return vma_addr;
}

uint64
sys_munmap(void)
{
  uint64 addr;
  int length;

  argaddr(0, &addr);
  argint(1, &length);

  struct proc *p = myproc();

  // Find the VMA containing this address
  int i;
  for(i = 0; i < NVMA; i++) {
    if(p->vmas[i].valid && addr >= p->vmas[i].addr &&
       addr < p->vmas[i].addr + p->vmas[i].length)
      break;
  }
  if(i >= NVMA)
    return -1;

  struct vma *v = &p->vmas[i];
  uint64 va = PGROUNDDOWN(addr);
  uint64 va_end = PGROUNDUP(addr + length);
  if(va_end > v->addr + v->length)
    va_end = v->addr + v->length;

  // Write back dirty pages if MAP_SHARED
  if(v->flags & MAP_SHARED) {
    ilock(v->f->ip);
    for(uint64 a = va; a < va_end; a += PGSIZE) {
      pte_t *pte = walk(p->pagetable, a, 0);
      if(pte && (*pte & PTE_V) && (*pte & PTE_D)) {
        uint64 pa = PTE2PA(*pte);
        uint off = a - v->addr + v->offset;
        begin_op();
        writei(v->f->ip, 1, a, off, PGSIZE);
        end_op();
      }
    }
    iunlock(v->f->ip);
  }

  // Free physical pages and unmap
  for(uint64 a = va; a < va_end; a += PGSIZE) {
    pte_t *pte = walk(p->pagetable, a, 0);
    if(pte && (*pte & PTE_V)) {
      uint64 pa = PTE2PA(*pte);
      kfree((void*)pa);
      *pte = 0;
    }
  }

  // Handle partial unmap
  if(va == v->addr && va_end == v->addr + v->length) {
    // Full unmap
    fileclose(v->f);
    v->valid = 0;
  } else if(va == v->addr) {
    // Unmap from the start
    v->addr = va_end;
    v->length -= (va_end - va);
    v->offset += (va_end - va);
  } else if(va_end == v->addr + v->length) {
    // Unmap from the end
    v->length -= (va_end - va);
  }

  return 0;
}
