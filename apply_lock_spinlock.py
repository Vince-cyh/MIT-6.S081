#!/usr/bin/env python3
"""Apply Lab 7 lock changes to spinlock.h and spinlock.c - rwspinlock implementation"""

# Update spinlock.h - add fields to rwspinlock
with open('kernel/spinlock.h', 'r') as f:
    content = f.read()

old_rwspinlock = """struct rwspinlock {
  // Replace this with your implementation.
  struct spinlock l;
};"""

new_rwspinlock = """struct rwspinlock {
  struct spinlock l;
  int readers;         // Number of active readers
  int writer;          // Is a writer active? (0 or 1)
  int write_waiters;   // Number of waiting writers
};"""

content = content.replace(old_rwspinlock, new_rwspinlock)

with open('kernel/spinlock.h', 'w') as f:
    f.write(content)

print("spinlock.h updated successfully")

# Update spinlock.c - implement rwspinlock functions
with open('kernel/spinlock.c', 'r') as f:
    content = f.read()

old_read_acquire = """static void
read_acquire_inner(struct rwspinlock *rwlk)
{
  // Replace this with your implementation.
  acquire(&rwlk->l);
}"""

new_read_acquire = """static void
read_acquire_inner(struct rwspinlock *rwlk)
{
  acquire(&rwlk->l);
  while(rwlk->writer || rwlk->write_waiters > 0) {
    release(&rwlk->l);
    acquire(&rwlk->l);
  }
  rwlk->readers++;
  release(&rwlk->l);
}"""

content = content.replace(old_read_acquire, new_read_acquire)

old_read_release = """static void
read_release_inner(struct rwspinlock *rwlk)
{
  // Replace this with your implementation.
  release(&rwlk->l);
}"""

new_read_release = """static void
read_release_inner(struct rwspinlock *rwlk)
{
  acquire(&rwlk->l);
  rwlk->readers--;
  release(&rwlk->l);
}"""

content = content.replace(old_read_release, new_read_release)

old_write_acquire = """static void
write_acquire_inner(struct rwspinlock *rwlk)
{
  // Replace this with your implementation.
  acquire(&rwlk->l);
}"""

new_write_acquire = """static void
write_acquire_inner(struct rwspinlock *rwlk)
{
  acquire(&rwlk->l);
  rwlk->write_waiters++;
  while(rwlk->readers > 0 || rwlk->writer) {
    release(&rwlk->l);
    acquire(&rwlk->l);
  }
  rwlk->write_waiters--;
  rwlk->writer = 1;
  release(&rwlk->l);
}"""

content = content.replace(old_write_acquire, new_write_acquire)

old_write_release = """static void
write_release_inner(struct rwspinlock *rwlk)
{
  // Replace this with your implementation.
  release(&rwlk->l);
}"""

new_write_release = """static void
write_release_inner(struct rwspinlock *rwlk)
{
  acquire(&rwlk->l);
  rwlk->writer = 0;
  release(&rwlk->l);
}"""

content = content.replace(old_write_release, new_write_release)

old_initrwlock = """void
initrwlock(struct rwspinlock *rwlk)
{
  // Replace this with your implementation.
  initlock(&rwlk->l, "rwlk");
}"""

new_initrwlock = """void
initrwlock(struct rwspinlock *rwlk)
{
  initlock(&rwlk->l, "rwlk");
  rwlk->readers = 0;
  rwlk->writer = 0;
  rwlk->write_waiters = 0;
}"""

content = content.replace(old_initrwlock, new_initrwlock)

with open('kernel/spinlock.c', 'w') as f:
    f.write(content)

print("spinlock.c updated successfully")
