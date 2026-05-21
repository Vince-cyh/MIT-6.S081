#!/usr/bin/env python3
"""Apply Lab 7 lock changes to kalloc.c - per-CPU free lists"""

import re

with open('kernel/kalloc.c', 'r') as f:
    content = f.read()

# Replace single kmem with per-CPU kmems
old_kmem = """struct {
  struct spinlock lock;
  struct run *freelist;
} kmem;"""

new_kmem = """struct {
  struct spinlock lock;
  struct run *freelist;
} kmems[NCPU];"""

content = content.replace(old_kmem, new_kmem)

# Replace kinit
old_kinit = """void
kinit()
{
  initlock(&kmem.lock, "kmem");
  freerange(end, (void*)PHYSTOP);
}"""

new_kinit = """void
kinit()
{
  for(int i = 0; i < NCPU; i++) {
    initlock(&kmems[i].lock, "kmem");
  }
  freerange(end, (void*)PHYSTOP);
}"""

content = content.replace(old_kinit, new_kinit)

# Replace kfree
old_kfree = """void
kfree(void *pa)
{
  struct run *r;

  if(((uint64)pa % PGSIZE) != 0 || (char*)pa < end || (uint64)pa >= PHYSTOP)
    panic("kfree");

  // Fill with junk to catch dangling refs.
  memset(pa, 1, PGSIZE);

  r = (struct run*)pa;

  acquire(&kmem.lock);
  r->next = kmem.freelist;
  kmem.freelist = r;
  release(&kmem.lock);
}"""

new_kfree = """void
kfree(void *pa)
{
  struct run *r;

  if(((uint64)pa % PGSIZE) != 0 || (char*)pa < end || (uint64)pa >= PHYSTOP)
    panic("kfree");

  // Fill with junk to catch dangling refs.
  memset(pa, 1, PGSIZE);

  r = (struct run*)pa;

  push_off();
  int id = cpuid();
  acquire(&kmems[id].lock);
  r->next = kmems[id].freelist;
  kmems[id].freelist = r;
  release(&kmems[id].lock);
  pop_off();
}"""

content = content.replace(old_kfree, new_kfree)

# Replace kalloc
old_kalloc = """void *
kalloc(void)
{
  struct run *r;

  acquire(&kmem.lock);
  r = kmem.freelist;
  if(r)
    kmem.freelist = r->next;
  release(&kmem.lock);

  if(r)
    memset((char*)r, 5, PGSIZE); // fill with junk
  return (void*)r;
}"""

new_kalloc = """void *
kalloc(void)
{
  struct run *r;

  push_off();
  int id = cpuid();
  acquire(&kmems[id].lock);
  r = kmems[id].freelist;
  if(r)
    kmems[id].freelist = r->next;
  release(&kmems[id].lock);

  // Steal from other CPUs if our list is empty
  if(!r) {
    for(int i = 0; i < NCPU; i++) {
      if(i == id) continue;
      acquire(&kmems[i].lock);
      r = kmems[i].freelist;
      if(r) {
        kmems[i].freelist = r->next;
        release(&kmems[i].lock);
        break;
      }
      release(&kmems[i].lock);
    }
  }
  pop_off();

  if(r)
    memset((char*)r, 5, PGSIZE); // fill with junk
  return (void*)r;
}"""

content = content.replace(old_kalloc, new_kalloc)

with open('kernel/kalloc.c', 'w') as f:
    f.write(content)

print("kalloc.c updated successfully")
