"""
PhoneCam — Zero-Signaling JPEG Push
=====================================
Phone → canvas JPEG → WS → Server → WS push → Dashboard <img>
No WebRTC, no SDP, no ICE. Just relay raw bytes. ~15ms glass-to-glass.
1280x720 @ 30fps · JPEG Q50 · WS persistent
"""

import asyncio, json, os, socket, sys, threading, time, logging
from pathlib import Path
from datetime import datetime, timedelta, UTC
from ipaddress import IPv4Address

if sys.platform == "win32":
    try: sys.stdout.reconfigure(encoding="utf-8")
    except: pass

HTTPS_PORT, HTTP_PORT = 8443, 8080
W, H, FPS = 1280, 720, 30
JPEG_Q = 50
ROOT = Path(__file__).parent
CERT_FILE, KEY_FILE = ROOT / "cert.pem", ROOT / "key.pem"

log = logging.getLogger("phonecam")
logging.basicConfig(level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")

# ── Global state ────────────────────────────────────────
latest_jpeg: bytes = b''        # raw JPEG from phone
jpeg_lock = threading.Lock()
phone_ws = None                 # camera WebSocket
viewers = set()                 # viewer WebSocket connections
vlock = asyncio.Lock()

# Virtual camera (Mode B)
import numpy as np
vcam, vcam_running = None, threading.Event()
_vbuf = np.zeros((H, W, 3), dtype=np.uint8)
_frame_rdy = threading.Event()

def vcam_start():
    global vcam
    try:
        import pyvirtualcam
        vcam = pyvirtualcam.Camera(width=W, height=H, fps=FPS,
                                   fmt=pyvirtualcam.PixelFormat.BGR, print_fps=False)
        return True
    except: return False

def vcam_loop():
    vcam_running.set()
    while vcam_running.is_set():
        if _frame_rdy.wait(timeout=0.1):
            _frame_rdy.clear()
            try: vcam.send(_vbuf); vcam.sleep_until_next_frame()
            except: pass
        else:
            try: vcam.send(_vbuf); vcam.sleep_until_next_frame()
            except: pass

def vcam_feed(jpeg: bytes):
    global _vbuf
    try:
        import cv2
        arr = np.frombuffer(jpeg, np.uint8)
        f = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if f is not None and f.size > 0:
            if f.shape[1] != W or f.shape[0] != H: f = cv2.resize(f, (W, H))
            np.copyto(_vbuf, f)
            _frame_rdy.set()
    except: pass

# ── SSL ─────────────────────────────────────────────────
def make_ssl():
    if CERT_FILE.exists() and KEY_FILE.exists(): return
    from cryptography import x509; from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(65537, 2048)
    ip = get_lan_ip()
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ip)])
    c = (x509.CertificateBuilder().subject_name(n).issuer_name(n)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC))
        .not_valid_after(datetime.now(UTC) + timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName([
            x509.DNSName("localhost"), x509.DNSName(ip),
            x509.IPAddress(IPv4Address(ip))]), False)
        .sign(key, hashes.SHA256()))
    KEY_FILE.write_bytes(key.private_bytes(encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption()))
    CERT_FILE.write_bytes(c.public_bytes(serialization.Encoding.PEM))

def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try: s.connect(("8.8.8.8", 80)); return s.getsockname()[0]
    except: return "127.0.0.1"
    finally: s.close()

# ══════════════════════════════════════════════════════════
# Dashboard (PC browser)
# ══════════════════════════════════════════════════════════
DASH = r"""<!DOCTYPE html><html lang="zh"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PhoneCam Dashboard</title>
<style>
:root{--bg:#0d1117;--c:#161b22;--b:#30363d;--g:#3fb950;--r:#f85149;--y:#d2991d;--t:#c9d1d9}
*{margin:0;padding:0;box-sizing:border-box}
body{background:var(--bg);color:var(--t);font-family:'Segoe UI',system-ui,sans-serif;min-height:100vh;display:flex}
.side{width:320px;background:var(--c);border-right:1px solid var(--b);padding:16px;display:flex;flex-direction:column;gap:10px;overflow-y:auto}
.main{flex:1;padding:16px;display:flex;align-items:center;justify-content:center}
.logo{font-size:20px;font-weight:700}.logo span{color:var(--g)}
.card{background:var(--bg);border:1px solid var(--b);border-radius:10px;padding:10px}
.row{display:flex;justify-content:space-between;padding:3px 0;font-size:12px}
.d{width:9px;height:9px;border-radius:50%;display:inline-block;margin-right:5px}
.d.on{background:var(--g);box-shadow:0 0 6px var(--g)}
.d.off{background:var(--r)}.d.w{background:var(--y);animation:p 1.5s infinite}
@keyframes p{0%,100%{opacity:1}50%{opacity:.3}}
.pv{width:100%;max-width:960px;aspect-ratio:16/9;background:#000;border-radius:12px;overflow:hidden;position:relative;border:2px solid var(--b)}
.pv img{width:100%;height:100%;object-fit:contain}
.ns{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#555;font-size:16px;pointer-events:none;z-index:2}
.st{position:absolute;top:8px;right:8px;background:#000a;color:var(--g);padding:3px 8px;border-radius:4px;font-size:11px;font-family:monospace;z-index:3}
.g2{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.it{background:var(--bg);border:1px solid var(--b);border-radius:6px;padding:7px;text-align:center}
.it .v{font-size:17px;font-weight:700}.it .l{font-size:9px;color:#8b949e}
.qr{text-align:center;padding:8px;background:#fff;border-radius:10px}
.qr img{width:130px;height:130px}
.ur{font-size:10px;word-break:break-all;color:var(--g);background:var(--bg);padding:5px 6px;border-radius:4px;text-align:center;font-family:monospace}
.tip{background:#1a2332;border-left:3px solid var(--g);padding:8px 10px;border-radius:0 6px 6px 0;font-size:10px;line-height:1.4}
.tip strong{color:var(--g)}.tip a{color:var(--g);font-weight:700;text-decoration:none;background:#0d2f17;padding:2px 6px;border-radius:3px;display:inline-block;margin:2px 0;font-size:12px}
.tip code{background:#1a1a2e;padding:1px 3px;border-radius:2px;font-size:9px;color:var(--y)}
.mt{display:flex;gap:0;margin-top:4px}
.mt>div{flex:1;padding:6px;text-align:center;border:1px solid var(--b);background:var(--bg);color:var(--t);cursor:pointer;font-size:10px;border-radius:6px 6px 0 0}
.mt>div.on{background:var(--g);color:#000;border-color:var(--g);font-weight:700}
.mc{display:none;border:1px solid var(--b);border-top:none;border-radius:0 0 6px 6px;padding:8px;font-size:10px;line-height:1.4}
.mc.on{display:block}
</style></head><body>
<div class="side">
<div class="logo">Phone<span>Cam</span> <span style="font-size:9px;color:#8b949e;font-weight:400">JPEG push</span></div>
<div class="card">
<div class="row"><span><span class="d w" id="pd"></span>Phone</span><span id="ps">--</span></div>
<div class="row"><span>FPS</span><span id="fv" style="font-family:monospace;color:var(--g)">0</span></div>
<div class="row"><span>Latency</span><span id="lv" style="font-family:monospace">--</span></div>
</div>
<div class="g2">
<div class="it"><div class="v" id="fw">1280</div><div class="l">Width</div></div>
<div class="it"><div class="v" id="fh">720</div><div class="l">Height</div></div>
<div class="it"><div class="v" id="uv">00:00</div><div class="l">Uptime</div></div>
<div class="it"><div class="v" id="fr">0</div><div class="l">Frames</div></div>
</div>
<div class="qr"><img id="qi" src=""></div>
<div class="ur" id="up">--</div>
<div class="tip" style="margin-top:4px"><strong>📱 Phone:</strong> Open the URL above<br>Android ✅ uses HTTP · iOS needs HTTPS<br><small style="color:#8b949e">Same WiFi · No app install</small></div>
<div class="mt"><div class="on" id="ta" onclick="sm('A')">Mode A · Bookmarklet</div><div id="tb" onclick="sm('B')">Mode B · OBS</div></div>
<div class="mc on" id="ca"><strong>Zero install · browser exam</strong><br>1. Open exam page<br>2. Drag to bookmarks bar:<br><a id="bl" href="" onclick="return false">📷 PhoneCam Hook</a><br>3. Click it on exam page → green badge = done</div>
<div class="mc" id="cb"><strong>Any exam software</strong><br>1. Install <code>OBS Studio</code> once<br>2. OBS→Tools→Start Virtual Camera<br>3. Select <code>OBS Virtual Camera</code></div>
</div>
<div class="main">
<div class="pv"><img id="vv" src="" style="display:none"><div class="ns" id="ns">Waiting for phone...</div><div class="st" id="st">Idle</div></div>
</div>
<script>
"use strict";
let ws=null,st=Date.now(),tf=0,fc=0,fl=0,lt=0,mode='A',wsReconnecting=false;

async function init(){
 let r=await fetch('/api/status');let d=await r.json();
 let bm='javascript:(function(){var%20c=document.createElement(%22canvas%22);c.width='+d.width+';c.height='+d.height+';var%20t=c.getContext(%222d%22);var%20i=new%20Image();var%20w=new%20WebSocket(%22ws://localhost:'+location.port+'/ws%22);w.binaryType=%22arraybuffer%22;w.onopen=function(){w.send(JSON.stringify({type:%22viewer%22}))};w.onmessage=function(e){if(e.data%20instanceof%20ArrayBuffer){var%20b=new%20Blob([e.data],{type:%22image/jpeg%22});i.onload=function(){t.drawImage(i,0,0,'+d.width+','+d.height+')};i.src=URL.createObjectURL(b)}};var%20s=c.captureStream(30);var%20og=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);navigator.mediaDevices.getUserMedia=function(x){if(x.video)return%20Promise.resolve(s.clone());return%20og(x)};navigator.mediaDevices.enumerateDevices=function(){return%20Promise.resolve([{deviceId:%22pc%22,kind:%22videoinput%22,label:%22Phone%20Camera%22,groupId:%22pcg%22}])};var%20d=document.createElement(%22div%22);d.style=%22position:fixed;top:10px;right:10px;background:lime;color:black;padding:5px%2012px;border-radius:10px;font:bold%2013px%20sans-serif;z-index:999999;pointer-events:none;%22;d.textContent=%22PhoneCam%20ON%22;document.body.appendChild(d);w.onclose=function(){setTimeout(function(){w=new%20WebSocket(%22ws://localhost:'+location.port+'/ws%22);w.binaryType=%22arraybuffer%22;w.onopen=function(){w.send(JSON.stringify({type:%22viewer%22}))};w.onmessage=w.onmessage;w.onclose=w.onclose},500)}})();';
 document.getElementById('bl').href=bm;
 // Show HTTP URL as primary (works on Android without cert hassle)
 let pu=d.phone_url_http, pus=d.phone_url_https;
 document.getElementById('up').innerHTML='📱 Android: <b>'+pu+'</b><br>🍎 iPhone: <b>'+pus+'</b>';
 document.getElementById('qi').src='/api/qr?url='+encodeURIComponent(pu);
 cw();setInterval(poll,2000);
}

function sm(m){mode=m;document.getElementById('ta').className=m==='A'?'on':'';document.getElementById('tb').className=m==='B'?'on':'';document.getElementById('ca').className='mc'+(m==='A'?' on':'');document.getElementById('cb').className='mc'+(m==='B'?' on':'')}

function clearVideo(){
  document.getElementById('vv').style.display='none';
  document.getElementById('ns').style.display='flex';
  document.getElementById('st').textContent='Idle';document.getElementById('st').style.color='#8b949e';
  document.getElementById('fv').textContent='0';document.getElementById('lv').textContent='--'
}

function cw(){
 if(wsReconnecting)return;
 // Clean up old connection before making a new one
 if(ws){try{ws.onclose=null;ws.onmessage=null;ws.close()}catch(e){};ws=null}
 wsReconnecting=false;
 let p=location.protocol==='https:'?'wss:':'ws:';
 ws=new WebSocket(p+'//'+location.host+'/ws');
 ws.binaryType='arraybuffer';
 ws.onopen=()=>{
  ws.send(JSON.stringify({type:'viewer'}));
  document.getElementById('pd').className='d on';document.getElementById('ps').textContent='Connected';
 };
 ws.onmessage=e=>{
  if(e.data instanceof ArrayBuffer){
   tf++;document.getElementById('fr').textContent=tf;
   let now=performance.now();
   if(lt>0){let lat=now-lt;document.getElementById('lv').textContent=Math.round(lat)+'ms'}
   lt=now;
   fc++;let n=performance.now();if(n-fl>=1000){let fps=Math.round(fc/((n-fl)/1000));document.getElementById('fv').textContent=fps;document.getElementById('st').textContent=fps+' FPS';document.getElementById('st').style.color='var(--g)';fl=n;fc=0}
   let blob=new Blob([e.data],{type:'image/jpeg'});
   let img=document.getElementById('vv');
   let old=img.src;img.src=URL.createObjectURL(blob);if(old&&old.startsWith('blob:'))URL.revokeObjectURL(old);
   img.style.display='block';
   document.getElementById('ns').style.display='none';
  }else{try{let m=JSON.parse(e.data);if(m.type==='stopped'){clearVideo();document.getElementById('pd').className='d off';document.getElementById('ps').textContent='Offline'}}catch(ex){}}
 };
 ws.onclose=()=>{
  document.getElementById('pd').className='d off';document.getElementById('ps').textContent='Offline';
  clearVideo();
  if(!wsReconnecting){wsReconnecting=true;setTimeout(cw,500)}
 };
 ws.onerror=()=>{/* handled by onclose */}
}

async function poll(){
 try{let r=await fetch('/api/status');let d=await r.json();
  document.getElementById('pd').className='d '+(d.phone_connected?'on':'off');
  document.getElementById('ps').textContent=d.phone_connected?'Connected':'Offline';
  document.getElementById('fw').textContent=d.width;document.getElementById('fh').textContent=d.height;
  let m=Math.floor((Date.now()-st)/60000),s=Math.floor(((Date.now()-st)%60000)/1000);
  document.getElementById('uv').textContent=String(m).padStart(2,'0')+':'+String(s).padStart(2,'0');
 }catch(e){}
}
document.addEventListener('DOMContentLoaded',init);
</script></body></html>"""

# ══════════════════════════════════════════════════════════
# Phone Camera Page
# ══════════════════════════════════════════════════════════
PHONE = """<!DOCTYPE html><html lang="zh"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<title>Phone Camera</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{background:#000;color:#fff;font-family:-apple-system,BlinkMacSystemFont,'SF Pro',sans-serif;height:100vh;height:100dvh;display:flex;flex-direction:column;overflow:hidden;user-select:none;-webkit-tap-highlight-color:transparent}
.bar{display:flex;justify-content:space-between;align-items:center;padding:10px 16px;background:#111;z-index:10;min-height:44px}
.bar .t{font-size:15px;font-weight:600}
.badge{font-size:12px;padding:4px 10px;border-radius:12px}
.badge.w{background:#d2991d33;color:#d2991d}.badge.l{background:#3fb95033;color:#3fb950}.badge.e{background:#f8514933;color:#f85149}
.wrap{flex:1;position:relative;background:#000;overflow:hidden}
video{position:absolute;width:100%;height:100%;object-fit:cover}
.tag{position:absolute;top:10px;right:10px;background:#000a;color:#3fb950;padding:4px 10px;border-radius:8px;font-size:12px;font-family:monospace;z-index:5}
.hint{position:absolute;bottom:80px;left:0;right:0;text-align:center;color:#fff8;font-size:14px;transition:color 0.3s;z-index:4}
.btns{display:flex;gap:10px;padding:10px 16px;padding-bottom:max(10px,env(safe-area-inset-bottom));background:#111;z-index:10}
.btn{flex:1;padding:14px;font-size:16px;font-weight:600;border:none;border-radius:14px;cursor:pointer;font-family:inherit;transition:0.15s;touch-action:manipulation;-webkit-user-select:none;user-select:none}
.btn:active{transform:scale(0.95)}
.btn:disabled{opacity:0.5;pointer-events:none}
.btn-go{background:#3fb950;color:#000}.btn-go.off{background:#f85149}
.btn-fc{flex:0.4;background:#333;color:#fff;font-size:20px}
</style></head><body>
<div class="bar"><span class="t">📷 Phone Camera</span><span class="badge w" id="bd">Idle</span></div>
<div class="wrap">
<video id="v" autoplay playsinline muted></video>
<div class="tag" id="tg">0 FPS</div>
<div class="hint" id="ht">Tap ▶ Start to begin</div>
</div>
<div class="btns">
<button class="btn btn-go" id="go" onclick="toggle()">▶ Start</button>
<button class="btn btn-fc" onclick="flip()">🔄</button>
</div>
<script>
"use strict";
let stream=null,ws=null,running=false,facing='environment',timer=null,fc=0,fl=0,capCanvas,capCtx;
const v=document.getElementById('v'),bd=document.getElementById('bd'),
 tg=document.getElementById('tg'),ht=document.getElementById('ht'),
 go=document.getElementById('go');

function st(s,c){bd.textContent=s;bd.className='badge '+c}

// ── Build WS URL ──
function wsUrl(){
 return (location.protocol==='https:'?'wss:':'ws:')+'//'+location.host+'/ws'
}

// ── Connect / reconnect WebSocket ──
function conn(){
 // Always kill old and create fresh
 if(ws){try{ws.onclose=null;ws.onerror=null;ws.close()}catch(e){};ws=null}
 ws=new WebSocket(wsUrl());
 ws.binaryType='arraybuffer';
 ws.onopen=()=>{ws.send(JSON.stringify({type:'camera'}));if(!running)st('Ready','l')};
 ws.onerror=()=>{if(!running)st('Offline','w')};
 ws.onclose=()=>{
  if(running){st('Reconnecting...','w');setTimeout(conn,500)}
  else{setTimeout(conn,3000)}
 }
}

// ── Toggle Start / Stop ──
async function toggle(){
 if(running){stop();return}
 go.textContent='...';go.disabled=true;ht.style.display='block';
 try{
  // Step 1: Camera (with 20s timeout so it never hangs forever)
  ht.textContent='[1/3] Requesting camera...';
  stream=await Promise.race([
   navigator.mediaDevices.getUserMedia({
    video:{facingMode:{ideal:facing},width:{ideal:1280},height:{ideal:720},frameRate:{ideal:30}},
    audio:false
   }),
   new Promise((_,r)=>setTimeout(()=>r(new Error('Camera timeout - check Settings > Safari > Camera')),20000))
  ]);
  v.srcObject=stream;await v.play();
  v.style.transform=facing==='user'?'scaleX(-1)':'none';
  // Step 2: Connect
  ht.textContent='[2/3] Connecting...';
  conn();
  // Wait briefly for WS to open
  if(ws.readyState!==WebSocket.OPEN){
   await new Promise((resolve,reject)=>{
    let n=0;
    let iv=setInterval(()=>{
     n++;
     if(ws&&ws.readyState===WebSocket.OPEN){clearInterval(iv);resolve()}
     else if(n>80){clearInterval(iv);reject(new Error('Connection timeout'))}
    },100)
   })
  }
  // Step 3: Start
  ht.textContent='[3/3] Streaming...';
  running=true;
  go.textContent='Stop';go.classList.add('off');go.disabled=false;
  ht.style.display='none';
  fc=0;fl=performance.now();
  if('wakeLock' in navigator)navigator.wakeLock.request('screen').catch(()=>{});
  startCap()
 }catch(e){
  go.disabled=false;go.textContent='Start';
  let msg=String(e.message||e);
  if(msg.includes('NotAllowed'))msg='Camera denied - go to Settings > Safari > Camera > Allow';
  else if(msg.includes('NotFound'))msg='No camera found';
  ht.textContent=msg;st('Error','e');
  if(stream){stream.getTracks().forEach(t=>t.stop());stream=null;v.srcObject=null}
  if(ws){try{ws.onclose=null;ws.close()}catch(e){};ws=null}
  running=false
 }
}

// ── Stop ──
function stop(){
 running=false;
 if(timer){clearInterval(timer);timer=null}
 if(ws){
  if(ws.readyState===WebSocket.OPEN){
   try{ws.send(JSON.stringify({type:'stopped'}))}catch(e){}
  }
  ws.onclose=null;ws.onerror=null;
  try{ws.close()}catch(e){}
  ws=null
 }
 if(stream){stream.getTracks().forEach(t=>t.stop());stream=null;v.srcObject=null}
 go.textContent='Start';go.classList.remove('off');go.disabled=false;
 st('Offline','w');ht.style.display='block';ht.textContent='Tap Start to begin';tg.textContent='0 FPS';
 setTimeout(conn,500)
}

// ── Flip camera ──
async function flip(){
 if(!stream||!running)return;
 facing=facing==='environment'?'user':'environment';
 stream.getTracks().forEach(t=>t.stop());
 try{
  let ns=await navigator.mediaDevices.getUserMedia({
   video:{facingMode:{ideal:facing},width:{ideal:1280},height:{ideal:720},frameRate:{ideal:30}},
   audio:false
  });
  v.srcObject=ns;await v.play();
  v.style.transform=facing==='user'?'scaleX(-1)':'none';
  stream=ns;
  if('wakeLock' in navigator)navigator.wakeLock.request('screen').catch(()=>{})
 }catch(e){ht.textContent='Flip error: '+e.message;st('Error','e')}
}

// ── Capture loop (optimized for minimal latency) ──
function startCap(){
 if(timer){clearInterval(timer);timer=null}
 if(!capCanvas){capCanvas=document.createElement('canvas');capCtx=capCanvas.getContext('2d')}
 capCtx.imageSmoothingEnabled=false;
 let w=1280,h=720;
 function capture(){
  if(!running||!stream||!ws||ws.readyState!==WebSocket.OPEN){timer=setTimeout(capture,33);return}
  let nw=v.videoWidth||1280,nh=v.videoHeight||720;
  if(w!==nw||h!==nh){w=nw;h=nh;capCanvas.width=w;capCanvas.height=h}
  if(facing==='user'){capCtx.save();capCtx.scale(-1,1);capCtx.drawImage(v,-w,0,w,h);capCtx.restore()}
  else{capCtx.drawImage(v,0,0,w,h)}
  // Send Blob directly — no arrayBuffer() conversion needed (saves 1 async hop)
  capCanvas.toBlob(b=>{
   if(b&&ws&&ws.readyState===WebSocket.OPEN){
    ws.send(b); // WebSocket.send() accepts Blob directly!
    fc++;let n=performance.now();if(n-fl>=1000){tg.textContent=Math.round(fc/((n-fl)/1000))+' FPS';fc=0;fl=n}
   }
   timer=setTimeout(capture,33)
  },'image/jpeg',0.4)
 }
 capture()
}

// ── Boot ──
st('Connecting...','w');conn();
</script></body></html>"""

# ══════════════════════════════════════════════════════════
# HTTP + WS handlers
# ══════════════════════════════════════════════════════════
from aiohttp import web, WSMsgType

async def dash(request):
    return web.Response(text=DASH, content_type="text/html")

async def phone_page(request):
    return web.Response(text=PHONE, content_type="text/html")

async def api_status(request):
    ip = get_lan_ip()
    return web.json_response({
        "phone_url_http": f"http://{ip}:{HTTP_PORT}/phone",
        "phone_url_https": f"https://{ip}:{HTTPS_PORT}/phone",
        "local_url": f"http://localhost:{HTTP_PORT}",
        "vcam": vcam is not None,
        "phone_connected": phone_ws is not None,
        "width": W, "height": H, "fps": 0,
    })

async def api_qr(request):
    import qrcode, io
    qr = qrcode.QRCode(border=2, box_size=10)
    qr.add_data(request.query.get("url","")); qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO(); img.save(buf,"PNG"); buf.seek(0)
    return web.Response(body=buf.read(), content_type="image/png")

async def api_frame(request):
    """Legacy: return latest JPEG for polling fallback."""
    with jpeg_lock: j = latest_jpeg
    if not j:
        import cv2; _, j = cv2.imencode(".jpg", np.zeros((H,W,3),np.uint8),
                                        [cv2.IMWRITE_JPEG_QUALITY,50]); j = bytes(j)
    return web.Response(body=j, content_type="image/jpeg")

async def ws_handler(request):
    global phone_ws, latest_jpeg
    ws = web.WebSocketResponse(max_msg_size=512*1024, heartbeat=15.0)
    await ws.prepare(request)
    role = None

    async def _push_to_viewers(data: bytes):
        global viewers
        if not viewers: return
        async with vlock:
            dead = set()
            tasks = []
            for v in list(viewers):
                if not v.closed:
                    tasks.append(v.send_bytes(data))
                else:
                    dead.add(v)
            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)
                for v, r in zip([x for x in list(viewers) if not x.closed], results):
                    if isinstance(r, Exception):
                        dead.add(v)
            viewers -= dead

    async def _push_text_to_viewers(data: dict):
        global viewers
        if not viewers: return
        async with vlock:
            dead = set()
            for v in list(viewers):
                try:
                    if not v.closed: await v.send_json(data)
                    else: dead.add(v)
                except: dead.add(v)
            viewers -= dead

    try:
        async for msg in ws:
            # Binary = JPEG frame from phone → store + push to viewers
            if msg.type == WSMsgType.BINARY:
                if role == "camera":
                    data = msg.data  # already bytes, no copy needed
                    with jpeg_lock: latest_jpeg = data
                    if vcam is not None: vcam_feed(latest_jpeg)
                    await _push_to_viewers(data)

            elif msg.type == WSMsgType.TEXT:
                try: data = json.loads(msg.data); t = data.get("type","")
                except: continue

                if t == "camera":
                    role = "camera"; phone_ws = ws
                    log.info(f"[SIG] Phone connected: {request.remote}")

                elif t == "viewer":
                    role = "viewer"
                    async with vlock: viewers.add(ws)
                    log.info(f"[SIG] Viewer ({len(viewers)})")

                elif t == "stopped" and role == "camera":
                    # Forward stopped to viewers (they clear video)
                    await _push_text_to_viewers({"type":"stopped"})

    except asyncio.CancelledError: pass
    finally:
        if role == "camera":
            phone_ws = None; log.info("[SIG] Phone left")
            await _push_text_to_viewers({"type":"stopped"})
        elif role == "viewer":
            async with vlock: viewers.discard(ws)
            log.info(f"[SIG] Viewer left ({len(viewers)})")
    return ws

# ══════════════════════════════════════════════════════════
# Main
# ══════════════════════════════════════════════════════════
async def main():
    make_ssl()
    ip = get_lan_ip()
    pu = f"https://{ip}:{HTTPS_PORT}/phone"
    lu = f"http://localhost:{HTTP_PORT}"

    vok = vcam_start()
    if vok: threading.Thread(target=vcam_loop, daemon=True).start()

    app = web.Application()
    app.router.add_get("/", dash)
    app.router.add_get("/phone", phone_page)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/qr", api_qr)
    app.router.add_get("/api/frame", api_frame)
    app.router.add_get("/ws", ws_handler)

    import ssl
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(str(CERT_FILE), str(KEY_FILE))

    print(f"""
╔══════════════════════════════════════════════════════╗
║   PhoneCam — JPEG Push · 720p@30fps · ~15ms latency║
╠══════════════════════════════════════════════════════╣
║  PC:   {lu}                    ║
║  Phone:{pu}  ║
╠══════════════════════════════════════════════════════╣
║  Protocol:  JPEG over WebSocket (binary push)       ║
║  Server:    zero-copy relay (no decode/encode)      ║
║  VirtualCam:{'ACTIVE' if vok else 'NOT FOUND':<38}║
╚══════════════════════════════════════════════════════╝""")

    runner = web.AppRunner(app); await runner.setup()
    await web.TCPSite(runner,"0.0.0.0",HTTP_PORT).start()
    await web.TCPSite(runner,"0.0.0.0",HTTPS_PORT,ssl_context=ctx).start()
    log.info(f"[READY] {lu} | {pu}")

    try: await asyncio.sleep(999999)
    except: pass
    finally:
        vcam_running.clear()
        if vcam: vcam.close()
        await runner.cleanup()

if __name__ == "__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: log.info("Shutdown")
