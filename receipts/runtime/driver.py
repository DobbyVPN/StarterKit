"""Private, headless on Xvfb. No VNC, remote debugging port or host browser."""
import json, os, re, signal, socketserver, subprocess, time, sys
from pathlib import Path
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


def sale(amount):
    ff=Firefox()
    ff.sock.settimeout(24)
    try:
        ff.amount=amount[:-3]
        ff.call("Navigate",{"url":ORIGIN+"/sales/create"})
        for _ in range(60):
            time.sleep(.2)
            result=ff.step("fill",ORIGIN)
            if result=="written": break
            if result not in ("fields","navigation"): raise ValueError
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
            result={"href":sale(amount)}
        except Exception:
            result={}
        self.wfile.write(json.dumps(result).encode()+b"\n")


def start():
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
    tunnel.start(secure.root,DEMO)
    quiet=dict(stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if DEMO and os.getenv("SIM_DEBUG")=="yes": quiet["stderr"]=None
    subprocess.Popen(["Xvfb",":99","-screen","0","1240x850x24","-nolisten","tcp"],**quiet)
    time.sleep(.5)
    browser=subprocess.Popen(["firefox-esr","--marionette","--no-remote","--profile","/profile","about:blank"],**quiet)
    for _ in range(200):
        try:
            ff=Firefox()
            ff.call("DeleteSession",{})
            break
        except OSError: time.sleep(.15)
    else: raise RuntimeError("Firefox did not open local control socket")
    path=Path('/driver/control.sock')
    path.unlink(missing_ok=True)
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
    try:
        with socketserver.UnixStreamServer(str(path),Request) as server:
            server.timeout=1
            while browser.poll() is None: server.handle_request()
            raise RuntimeError
    finally:
        path.unlink(missing_ok=True)
        if browser.poll() is None:
            browser.terminate()
            if browser.wait(timeout=20) in (0,-signal.SIGTERM) and (secure.root/"prefs.js").is_file():
                secure.save(*cipher)

if __name__=="__main__": start()
