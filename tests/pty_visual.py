#!/usr/bin/env python3
"""Rasterize native CUP/SGR frames in memory; never print host process rows.

Matched dimensions and interval; compare semantic regions, not volatile values.
The raster checks cell overflow and overlay erasure, not font rendering.
"""
import fcntl,os,pathlib,pty,re,select,signal,struct,sys,tempfile,termios,time
CSI=re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")
class Raster:
    def __init__(self,w,h):
        self.w,self.h=w,h;self.x=self.y=0;self.rows=[[" "]*w for _ in range(h)];self.wrap=0
    def apply(self,buf):
        s=buf.decode("utf-8","strict");i=0
        while i<len(s):
            ch=s[i]
            if ch=="\x1b":
                m=CSI.match(s,i)
                assert m,("unknown escape",repr(s[i:i+10]))
                i=m.end();args,_,cmd=m.groups()
                if args.startswith("?") or cmd=="m":continue
                a=[int(p or 0) for p in args.split(";")]
                if cmd in ("H","f"):
                    self.y=(a[0] or 1)-1;self.x=(a[1] or 1)-1 if len(a)>1 else 0
                    assert 0<=self.y<self.h and 0<=self.x<self.w
                elif cmd=="K":
                    for x in range(self.x,self.w):self.rows[self.y][x]=" "
                elif cmd=="J":
                    for y in range(self.y,self.h):
                        for x in range(self.x if y==self.y else 0,self.w):self.rows[y][x]=" "
                else:raise AssertionError(("unexpected CSI",cmd))
                continue
            i+=1
            if ch=="\r":self.x=0
            elif ch=="\n":self.y+=1
            elif ch>=" ":
                assert 0<=self.y<self.h and self.x<self.w,("cell overflow",self.x,self.y)
                self.rows[self.y][self.x]=ch;self.x+=1
        return self
    def text(self):return "\n".join("".join(row) for row in self.rows)
def run(exe,w,h):
    with tempfile.TemporaryDirectory(prefix="bloodtop-visual-") as tmp:
        pid,fd=pty.fork()
        if pid==0:
            fcntl.ioctl(0,termios.TIOCSWINSZ,struct.pack("HHHH",h,w,0,0))
            os.environ.update(TERM="xterm-256color",XDG_CONFIG_HOME=tmp,LANG="C.UTF-8")
            os.execv(exe,[exe,"-u","1000","-f","bloodtop-visual-owned-fixture-19463"])
        status=None
        def drain(sec):
            d=bytearray();end=time.monotonic()+sec
            while time.monotonic()<end:
                if select.select([fd],[],[],min(.1,max(0,end-time.monotonic())))[0]:
                    try:d.extend(os.read(fd,65536))
                    except OSError:break
            return bytes(d)
        try:
            first=drain(2.2);r=Raster(w,h).apply(first)
            text=r.text()
            assert "CPU HISTORY" in text and "MEM" in text and "DISK" in text and "PROC" in text
            assert "o options" in text and "╭" in text and "╯" in text
            if w>=120 and h>=50:
                ids=[line.split()[0][3:] for line in pathlib.Path("/proc/stat").read_text().splitlines() if re.match(r"cpu\d+ ",line)]
                if len(ids)<=24:
                    for actual in ids:assert re.search(r"\bC"+actual+r"\s",text),("missing core",actual)
            os.write(fd,b" ");r.apply(drain(1.3));paused=r.text()
            os.write(fd,b"?");overlay=drain(.4);r.apply(overlay);assert "HELP" in r.text()
            os.write(fd,b"\x1b");r.apply(drain(.4));assert r.text()==paused,"overlay left stale cells"
            os.write(fd,b"q");drain(.2);_,status=os.waitpid(pid,0);assert status==0
            print(f"{w}x{h}: complete raster, CPU identities, panel borders, help overlay erase; {len(first)} initial bytes")
        finally:
            if status is None:
                try:os.kill(pid,signal.SIGTERM)
                except ProcessLookupError:pass
                os.waitpid(pid,0)
            os.close(fd)
if __name__=="__main__":
    exe=str(pathlib.Path(sys.argv[1]).resolve(strict=True))
    for w,h in [(120,50),(88,25),(150,45)]:run(exe,w,h)
