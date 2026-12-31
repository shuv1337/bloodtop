#!/usr/bin/env python3
"""Native GPU/power panel and paused redraw smoke, no GPU load or live signals."""
import fcntl,os,pathlib,pty,re,select,signal,struct,sys,tempfile,termios,time
exe=str(pathlib.Path(sys.argv[1]).resolve(strict=True))
with tempfile.TemporaryDirectory(prefix="bloodtop-gpu-") as config:
    pid,fd=pty.fork()
    if pid==0:
        os.environ.update(TERM="xterm-256color",XDG_CONFIG_HOME=config)
        os.execv(exe,[exe,"-u","1000"])
    status=None
    def drain(seconds):
        data=bytearray();end=time.monotonic()+seconds
        while time.monotonic()<end:
            if select.select([fd],[],[],min(.1,max(0,end-time.monotonic())))[0]:
                try:data.extend(os.read(fd,65536))
                except OSError:break
        return bytes(data)
    try:
        fcntl.ioctl(fd,termios.TIOCSWINSZ,struct.pack("HHHH",50,120,0,0))
        first=drain(2.1)
        assert b"PROC" in first and b"\x1b[" in first
        gpu=(b"GeForce" in first or b"Apple AGX" in first or b"AMD" in first or b"Intel" in first)
        if b"GeForce" in first:assert b"GPU LOAD HISTORY" in first and b"VRAM" in first
        if b"Apple AGX" in first:assert b"Unified resident" in first and b"VRAM" not in first
        os.write(fd,b" ");pause=drain(1.4)
        silent=drain(2.2)
        assert not silent,("paused repeated output",len(silent))
        os.write(fd,b"G");switch=drain(.4)
        os.write(fd,b" ");resume=drain(2.3)
        assert len(resume)>1000
        for row,col in re.findall(rb"\x1b\[(\d+);(\d+)H",first+pause+switch+resume):
            assert 1<=int(row)<=50 and 1<=int(col)<=120,(row,col)
        os.write(fd,b"q")
        drain(.2)
        _,status=os.waitpid(pid,0)
        assert status==0
        print(f"GPU/power present={gpu}; paused duplicate redraw bytes={len(silent)}, resume bytes={len(resume)}, cursor bounds and clean quit verified")
    finally:
        if status is None:
            try:os.kill(pid,signal.SIGTERM)
            except ProcessLookupError:pass
            os.waitpid(pid,0)
        os.close(fd)
