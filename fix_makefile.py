import sys
c = open('Makefile').read()
old = '\t$U/_call\\\n\t$U/_bttest\nendif\n\nifeq ($(LAB),lazy)\nUPROGS'
new = '\t$U/_call\\\n\t$U/_bttest\\\n\t$U/_alarmtest\nendif\n\nifeq ($(LAB),lazy)\nUPROGS'
if old in c:
    c = c.replace(old, new)
    open('Makefile','w').write(c)
    print('Makefile updated!')
else:
    print('Pattern not found')
    idx = c.find('bttest')
    print(repr(c[idx:idx+100]))
