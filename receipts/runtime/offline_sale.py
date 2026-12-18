"""One fixed Firefox workflow in the disposable, disconnected profile."""
import sys
import time
sys.path.insert(0, '/')
from offline_firefox import Firefox as LocalFirefox, offline


class Firefox(LocalFirefox):
    amount = "199"
    def step(self, action, origin):
        return self.call("ExecuteScript", {"script": CHECK, "args": [action, origin, self.amount],
                                          "newSandbox": True, "sandbox": None})["value"]


# Return only status codes. Never read credentials, page text or saved browser data.
CHECK = r"""
const [action, origin, amount] = arguments;
if (location.origin !== origin || window !== window.top) return "origin";
const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
const norm = t => t.toLowerCase().replace(/\s+/g,' ').trim();
const atSale=location.pathname.replace(/\/$/,'')==='/sales/create';
if (action==='open' || action==='afterRevenue') {
  if(atSale) return 'opened';
  const controls=[...document.querySelectorAll('button,a,[role=button]')].filter(el=>
    visible(el) && !el.disabled && el.getAttribute('aria-disabled')!=='true' &&
    !el.closest('form') && !el.form && (!el.target || el.target==='_self'));
  const saleLinks=controls.filter(el=>el.tagName==='A' && el.href===origin+'/sales/create');
  const buttons=controls.filter(el=>/^\+?\s*(новая продажа|добавить продажу)$/.test(norm(el.innerText)));
  const sales=[...new Set([...saleLinks,...buttons])];
  if(sales.length>1)return 'ambiguous';
  if(sales.length===1){
    const btn=sales[0];
    if(btn.href && btn.href!==origin+'/sales/create')return 'origin';
    btn.click();
    return 'opened';
  }
  if(action==='afterRevenue')return 'no_button';
  const revenue=controls.filter(el=>el.tagName==='A' && el.origin===origin &&
    norm(el.innerText)==='выручка' && el.pathname!==location.pathname);
  if(revenue.length!==1)return 'no_button';
  revenue[0].click();
  return 'revenue';
}
if(!atSale) return 'navigation';
const inputs = [...document.querySelectorAll('input,textarea')].filter(el =>
  visible(el) && !el.disabled && !el.readOnly &&
  ['text','number','textarea','tel'].includes(el.type) &&
  !el.matches('[autocomplete=one-time-code],[autocomplete=username],[autocomplete=tel]'));
const label = el => norm([el.placeholder,el.getAttribute('aria-label'),
  ...Array.from(el.labels || [], l=>l.innerText),
  el.parentElement?.querySelectorAll('input,textarea').length===1 ? el.parentElement.querySelector('label')?.innerText : ''].filter(Boolean).join(' '));
const names = inputs.filter(el => /наименование|название (товара|услуги)/.test(label(el)));
const sums = inputs.filter(el => /стоимость|цена|сумма/.test(label(el)));
if (names.length!==1 || sums.length!==1 || names[0]===sums[0]) return 'fields';
const [name,price]=[names[0],sums[0]];
if (name.form !== price.form) return 'fields';
const service='Услуга по оптимизации сетевого подключения';
const matches=()=>name.value===service &&
  new RegExp('^'+amount+'([.,]0{1,2})?$').test(price.value.trim().replace(/\s*₽$/,''));
if (action==='verify') return matches()?'filled':'changed';
if (action!=='fill' || name.value.trim() || price.value.trim()) return 'busy';
function write(el,value){
  const proto = el.tagName==='INPUT'?HTMLInputElement.prototype:HTMLTextAreaElement.prototype;
  Object.getOwnPropertyDescriptor(proto,'value').set.call(el,value);
  el.dispatchEvent(new Event('input',{bubbles:true}));
  el.dispatchEvent(new Event('change',{bubbles:true}));
}
write(name,service);
if (!price.isConnected || price.value.trim() || name.value!==service) return 'changed';
write(price,amount);
return 'written';
"""
