"""Read one already displayed receipt after isolation. Only the exact receipt copy control may be clicked."""
import ctypes as c
import time
import re
import sys
sys.path.insert(0, '/')
from offline_firefox import Firefox, offline

LINK = re.compile(r'https://lknpd\.nalog\.ru/api/v1/receipt/[0-9]{12}/[a-zA-Z0-9_-]{6,64}/print')
READ = r"""
if(window.top!==window || location.origin!==arguments[0])return 'origin';
if(document.visibilityState!=='visible')return 'tab';
const valid = /^https:\/\/lknpd\.nalog\.ru\/api\/v1\/receipt\/[0-9]{12}\/[a-zA-Z0-9_-]{6,64}\/print$/;
if(valid.test(location.href))return location.href;
const visible = el => {
  const box=el.getBoundingClientRect();
  return box.width>0 && box.height>0 && box.bottom>0 && box.top<innerHeight &&
    box.right>0 && box.left<innerWidth && getComputedStyle(el).visibility==='visible';
};
const dialogs=[...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')].filter(visible);
const root=dialogs.at(-1)||document;
const norm=e=>(e.innerText||'').trim().toLowerCase().replace(/\s+/g,' ');
const copies=[...root.querySelectorAll('button,a,span,div,[role=button]')].filter(e=>
 visible(e) && norm(e)==='скопировать ссылку в буфер');
const leaf=copies.filter(e=>!copies.some(other=>other!==e && e.contains(other)));
if(leaf.length>1)return 'many';
if(leaf.length===1){
 const el=leaf[0].closest('a,button,[role=button]')||leaf[0];
 if(norm(el)!=='скопировать ссылку в буфер'||el.disabled||el.closest('form')||el.form||
    el.target||el.closest('[aria-disabled=true]')||el.hasAttribute('download'))return 'invalid';
 if(el.href && valid.test(el.href))return el.href;
 if(el.href && !el.getAttribute('href').startsWith('#') && el.href!==location.href)return 'invalid';
 const direct=el.getAttribute('data-clipboard-text');
 if(direct && valid.test(direct))return direct;
 return el;
}
const urls=new Set();
for (const el of root.querySelectorAll('a[href],iframe[src],embed[src],object[data],input[readonly]:not([type=password]),textarea[readonly]')){
 if(!visible(el))continue;
 const url=el.href||el.src||el.data||el.value;
 if(typeof url==='string' && valid.test(url))urls.add(url);
}
return urls.size===1?[...urls][0]:urls.size?'many':'missing';
"""

def copied(ff, element):
    # X11 inside the disposable container only. x11vnc runs with -nosel.
    if not offline(): return 'online'
    gtk=c.CDLL('libgtk-3.so.0')
    ptr=c.c_void_p
    gtk.gdk_atom_intern_static_string.restype=ptr
    gtk.gtk_clipboard_get.restype=ptr
    gtk.gtk_clipboard_wait_for_text.restype=ptr
    if not gtk.gtk_init_check(None,None): return 'driver'
    atom=ptr(gtk.gdk_atom_intern_static_string(b'CLIPBOARD'))
    clip=ptr(gtk.gtk_clipboard_get(atom))
    gtk.gtk_clipboard_set_text(clip,b'npd-empty',-1)
    ff.call('ElementClick',{'id':element})
    for _ in range(25):
        time.sleep(.08)
        gtk.gtk_main_iteration_do(False)
        raw=ptr(gtk.gtk_clipboard_wait_for_text(clip))
        if raw.value:
            try: value=c.string_at(raw).decode('utf8').strip()
            finally: gtk.g_free(raw)
            if value and value!='npd-empty':
                gtk.gtk_clipboard_set_text(clip,b'',0)
                return value if LINK.fullmatch(value) else 'invalid'
    return 'copy_failed'
