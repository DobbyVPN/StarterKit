"""Private, headless on Xvfb. No VNC, remote debugging port or host browser."""
import json, os, re, signal, socketserver, subprocess, time, sys
from pathlib import Path
import select, shutil, socket
import secure, tunnel
from offline_firefox import offline
from offline_sale import Firefox
from receipt_reader import READ, LINK, copied

ORIGIN = "https://lknpd.nalog.ru"
DEMO = os.environ["MODE"]=="simulation"
BUTTON = """
if (location.origin!==arguments[0] || location.pathname!='/sales/create' || window.top!==window) return false;
const targets=[...document.querySelectorAll('button,[role=button]')].filter(el=>
 el.getClientRects().length && !el.disabled && el.getAttribute('aria-disabled')!=='true'
 && el.innerText.trim().toLowerCase()==='выдать чек');
if(targets.length!==1)return false;
targets[0].click();return true;
"""


FIRST_SALE = """
if (location.origin!==arguments[0] || location.pathname!=='/sales/create' || window.top!==window) return false;
const visible=e=>e.getClientRects().length && getComputedStyle(e).visibility==='visible';
const norm=e=>e.innerText.trim().toLowerCase();
const dialogs=[...document.querySelectorAll('dialog[open],[role=dialog],.modal,[aria-modal=true]')].filter(visible);
const matches=dialogs.filter(d=>norm(d).startsWith('первая продажа') &&
    norm(d).includes('на основании предоставляемых сведений о полученных вами доходах') );
const buttons=new Set(matches.flatMap(d=>[...d.querySelectorAll('button')].filter(e=>
    visible(e) && !e.disabled && e.getAttribute('aria-disabled')!=='true' && norm(e)==='выдать чек')));
if(buttons.size!==1)return false;
[...buttons][0].click();return true;
"""


def execute(ff,js):
    return ff.call("ExecuteScript",dict(script=js,args=[ORIGIN],newSandbox=True,sandbox=None))["value"]


def sale(amount, ff):
    ff.sock.settimeout(24)
    try:
        ff.amount=amount[:-3]
        ff.call("Navigate",{"url":ORIGIN+"/sales/create"})
        for _ in range(60):
            time.sleep(.2)
            result=ff.step("fill",ORIGIN)
            if result=="written": break
            if result not in ("fields","navigation"):
                raise ValueError
        else: raise TimeoutError
        time.sleep(.5)
        if ff.step("verify",ORIGIN)!="filled" or execute(ff,BUTTON) is not True:
            raise ValueError
        confirmed=False
        for _ in range(70):
            time.sleep(.25)
            if not confirmed and execute(ff,FIRST_SALE) is True:
                confirmed=True
                continue
            value=execute(ff,READ)
            if isinstance(value,dict):
                value=copied(ff,value["element-6066-11e4-a52e-4f735466cecf"])
            if isinstance(value,str) and LINK.fullmatch(value):
                return value
        raise TimeoutError
    finally:
        ff.call("Navigate",{"url":"about:blank"})
        ff.call("DeleteSession",{})


class Request(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.connection.settimeout(3)
            amount=self.rfile.readline(24).decode().strip()
            if not re.fullmatch(r"[1-9][0-9]{0,6}[.]00",amount): raise ValueError
            ff = self.server.ready_session
            self.server.ready_session = None
            result={"href":sale(amount, ff or Firefox())}
        except Exception as exc:
            if DEMO:
                import traceback
                print("Stage",type(exc).__name__,[f.lineno for f in traceback.extract_tb(exc.__traceback__)],flush=True)
            result={}
        self.wfile.write(json.dumps(result).encode()+b"\n")


def run_batch(fd):
    if not offline() or not __debug__: raise RuntimeError
    os.umask(0o077)
    Path('/tmp/home').mkdir(exist_ok=True)
    if DEMO:
        # Only the disposable lab mounts the test vault.
        restoring=secure.vault.exists()
        cipher=secure.unlock(b"synthetic-only-rehearsal")
        marker=secure.root/"rehearsal.marker"
        if restoring:
            if marker.read_text()!="offline": raise RuntimeError
            Path("/tmp/restored").touch()
        else:
            marker.write_text("offline")
    else:
        if os.environ.get("MODE")!="browser" or not secure.vault.is_file(): raise RuntimeError
        secret=Path('/run/secrets/profile_key').read_bytes().strip()
        if len(secret)<16: raise ValueError
        cipher=secure.unlock(secret)
        del secret
        if not (secure.root/'prefs.js').is_file(): raise ValueError
    for name in ('sessionstore.jsonlz4','sessionCheckpoints.json','sessionstore.js'):
        (secure.root/name).unlink(missing_ok=True)
    (secure.root/'user.js').write_bytes(Path('/app/prefs').read_bytes())
    tunnel.trust_peer(secure.root)
    quiet=dict(stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if DEMO and os.getenv("SIM_DEBUG")=="yes": quiet["stderr"]=None
    display=subprocess.Popen(["Xvfb",":99","-screen","0","1240x850x24","-nolisten","tcp"],**quiet)
    time.sleep(.5)
    browser=subprocess.Popen(["firefox-esr","--marionette","--no-remote","--profile","/profile","about:blank"],**quiet)
    for _ in range(200):
        try:
            ff=Firefox()
            break
        except OSError: time.sleep(.15)
    else: raise RuntimeError("Firefox did not open local control socket")
    # The supervisor keeps listening during shutdown. A new job arriving
    # while we save the profile stays in the socket backlog for the next batch.
    idle = int(os.getenv("SIM_IDLE_SECONDS", "60")) if DEMO else 60
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    with socketserver.UnixStreamServer("", Request, bind_and_activate=False) as server:
        server.socket.close()
        server.socket = socket.socket(fileno=fd)
        server.ready_session = ff
        del ff
        server.timeout = 1
        deadline = time.monotonic() + idle
        while not stopping and time.monotonic() < deadline:
            if browser.poll() is not None:
                raise RuntimeError("Unexpected browser exit")
            if select.select([server], [], [], .5)[0]:
                server.handle_request()
                deadline = time.monotonic() + idle
    browser.terminate()
    if browser.wait(timeout=20) not in (0,-signal.SIGTERM) or not (secure.root/"prefs.js").is_file():
        raise RuntimeError("Profile was not closed cleanly")
    display.terminate()
    display.wait(timeout=4)
    secure.save(*cipher)
    for path in secure.root.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    shutil.rmtree('/tmp/home')


def start():
    if not offline() or not __debug__: raise RuntimeError
    os.umask(0o077)
    if not DEMO and (os.environ.get("MODE")!="browser" or not secure.vault.is_file()):
        raise RuntimeError
    relay = tunnel.start(DEMO)
    path=Path('/driver/control.sock')
    path.unlink(missing_ok=True)
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    try:
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            listener.listen(8)
            fd = listener.fileno()
            while not stopping:
                if not select.select([listener], [], [], .5)[0]:
                    continue
                # A fresh process releases Firefox, Xvfb and encryption buffers together.
                child = subprocess.Popen(
                    [sys.executable, "-Bu", __file__, str(fd)], pass_fds=(fd,))
                while child.poll() is None:
                    if stopping:
                        child.terminate()
                        child.wait(timeout=26)
                        break
                    time.sleep(.25)
                if child.returncode:
                    raise RuntimeError("Browser batch failed")
    finally:
        path.unlink(missing_ok=True)
        relay.shutdown()

if __name__=="__main__":
    if len(sys.argv)==1: start()
    else: run_batch(int(sys.argv[1]))
