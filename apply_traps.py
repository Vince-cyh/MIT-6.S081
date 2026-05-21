#!/usr/bin/env python3
"""Apply Lab 4 traps changes - backtrace, sigalarm, sigreturn"""

# 1. kernel/printf.c - Add backtrace() function
with open('kernel/printf.c', 'r') as f:
    content = f.read()

backtrace_func = """
void
backtrace(void)
{
  uint64 fp = r_fp();
  printf("backtrace:\\n");
  while(fp != 0) {
    uint64 ra = *(uint64*)(fp - 8);
    uint64 prev_fp = *(uint64*)(fp - 16);
    printf("%p\\n", ra);
    if(prev_fp == 0)
      break;
    fp = prev_fp;
  }
}
"""

# Add backtrace before printfinit
content = content.replace(
    "void\nprintfinit(void)\n{",
    backtrace_func + "void\nprintfinit(void)\n{"
)

with open('kernel/printf.c', 'w') as f:
    f.write(content)
print("printf.c updated")

# 2. kernel/proc.h - Add alarm fields to struct proc
with open('kernel/proc.h', 'r') as f:
    content = f.read()

old_proc_end = """  char name[16];               // Process name (debugging)
};"""

new_proc_end = """  char name[16];               // Process name (debugging)

  // Alarm fields for sigalarm/sigreturn
  int alarm_interval;          // Alarm interval (0 = disabled)
  uint64 alarm_handler;        // Alarm handler function pointer
  int alarm_ticks;             // Ticks since last alarm
  int alarm_active;            // Is alarm handler currently running?
  struct trapframe *alarm_trapframe; // Saved trapframe for alarm handler
};"""

content = content.replace(old_proc_end, new_proc_end)

with open('kernel/proc.h', 'w') as f:
    f.write(content)
print("proc.h updated")

# 3. kernel/proc.c - Add alarm_trapframe alloc/free in allocproc/freeproc
with open('kernel/proc.c', 'r') as f:
    content = f.read()

# In allocproc, after trapframe allocation, add alarm_trapframe allocation
old_allocproc = """  // Allocate a trapframe page.
  if((p->trapframe = (struct trapframe *)kalloc()) == 0){
    freeproc(p);
    release(&p->lock);
    return 0;
  }"""

new_allocproc = """  // Allocate a trapframe page.
  if((p->trapframe = (struct trapframe *)kalloc()) == 0){
    freeproc(p);
    release(&p->lock);
    return 0;
  }

  // Allocate a trapframe page for alarm handler.
  if((p->alarm_trapframe = (struct trapframe *)kalloc()) == 0){
    freeproc(p);
    release(&p->lock);
    return 0;
  }"""

content = content.replace(old_allocproc, new_allocproc)

# In freeproc, free alarm_trapframe
old_freeproc = """  if(p->trapframe)
    kfree((void*)p->trapframe);
  p->trapframe = 0;"""

new_freeproc = """  if(p->trapframe)
    kfree((void*)p->trapframe);
  p->trapframe = 0;
  if(p->alarm_trapframe)
    kfree((void*)p->alarm_trapframe);
  p->alarm_trapframe = 0;"""

content = content.replace(old_freeproc, new_freeproc)

# Also clear alarm fields in freeproc
old_state_unused = """  p->state = UNUSED;
}"""

new_state_unused = """  p->alarm_interval = 0;
  p->alarm_handler = 0;
  p->alarm_ticks = 0;
  p->alarm_active = 0;
  p->state = UNUSED;
}"""

content = content.replace(old_state_unused, new_state_unused)

with open('kernel/proc.c', 'w') as f:
    f.write(content)
print("proc.c updated")

# 4. kernel/trap.c - Add sigalarm handling in timer interrupt
with open('kernel/trap.c', 'r') as f:
    content = f.read()

old_yield = """  // give up the CPU if this is a timer interrupt.
  if(which_dev == 2)
    yield();"""

new_yield = """  // give up the CPU if this is a timer interrupt.
  if(which_dev == 2) {
    yield();
    // Handle sigalarm
    if(p->alarm_interval != 0) {
      p->alarm_ticks++;
      if(p->alarm_ticks >= p->alarm_interval && p->alarm_active == 0) {
        // Save trapframe and call handler
        memmove(p->alarm_trapframe, p->trapframe, sizeof(struct trapframe));
        p->alarm_active = 1;
        p->alarm_ticks = 0;
        p->trapframe->epc = p->alarm_handler;
      }
    }
  }"""

content = content.replace(old_yield, new_yield)

with open('kernel/trap.c', 'w') as f:
    f.write(content)
print("trap.c updated")

# 5. kernel/sysproc.c - Add sys_sigalarm and sys_sigreturn
with open('kernel/sysproc.c', 'r') as f:
    content = f.read()

sigalarm_funcs = """
uint64
sys_sigalarm(void)
{
  int interval;
  uint64 handler;
  argint(0, &interval);
  argaddr(1, &handler);
  struct proc *p = myproc();
  p->alarm_interval = interval;
  p->alarm_handler = handler;
  return 0;
}

uint64
sys_sigreturn(void)
{
  struct proc *p = myproc();
  uint64 saved_a0 = p->alarm_trapframe->a0;
  memmove(p->trapframe, p->alarm_trapframe, sizeof(struct trapframe));
  p->alarm_active = 0;
  return saved_a0;
}
"""

# Append at the end
content = content + sigalarm_funcs

with open('kernel/sysproc.c', 'w') as f:
    f.write(content)
print("sysproc.c updated")

# 6. kernel/syscall.h - Add SYS_sigalarm and SYS_sigreturn
with open('kernel/syscall.h', 'r') as f:
    content = f.read()

content = content + "#define SYS_sigalarm 22\n#define SYS_sigreturn 23\n"

with open('kernel/syscall.h', 'w') as f:
    f.write(content)
print("syscall.h updated")

# 7. kernel/syscall.c - Add syscall entries
with open('kernel/syscall.c', 'r') as f:
    content = f.read()

# Add extern declarations
content = content.replace(
    "extern uint64 sys_close(void);",
    "extern uint64 sys_close(void);\nextern uint64 sys_sigalarm(void);\nextern uint64 sys_sigreturn(void);"
)

# Add to syscall table
content = content.replace(
    "[SYS_close]   sys_close,",
    "[SYS_close]   sys_close,\n[SYS_sigalarm] sys_sigalarm,\n[SYS_sigreturn] sys_sigreturn,"
)

with open('kernel/syscall.c', 'w') as f:
    f.write(content)
print("syscall.c updated")

# 8. kernel/defs.h - Add backtrace() declaration
with open('kernel/defs.h', 'r') as f:
    content = f.read()

content = content.replace(
    "int             printf(char*, ...) __attribute__ ((format (printf, 1, 2)));",
    "int             printf(char*, ...) __attribute__ ((format (printf, 1, 2)));\nvoid            backtrace(void);"
)

with open('kernel/defs.h', 'w') as f:
    f.write(content)
print("defs.h updated")

# 9. user/user.h - Add declarations
with open('user/user.h', 'r') as f:
    content = f.read()

content = content.replace(
    "int uptime(void);",
    "int uptime(void);\nint backtrace(void);\nint sigalarm(int, void (*)(void));\nint sigreturn(void);"
)

with open('user/user.h', 'w') as f:
    f.write(content)
print("user.h updated")

# 10. user/usys.pl - Add entries
with open('user/usys.pl', 'r') as f:
    content = f.read()

content = content.replace(
    'entry("uptime");',
    'entry("uptime");\nentry("backtrace");\nentry("sigalarm");\nentry("sigreturn");'
)

with open('user/usys.pl', 'w') as f:
    f.write(content)
print("usys.pl updated")

print("\nAll traps lab changes applied successfully!")
