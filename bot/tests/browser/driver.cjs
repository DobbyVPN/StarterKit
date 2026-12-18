// Fixed local document only. No submit action for an actual tax website.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

async function fillSale(page, service, amount) {
  assert.match(amount, /^[0-9]{1,9}\.\d{2}$/);
  assert(Number(amount) > 0);
  await page.getByRole('button', {name:'Новая продажа', exact:true}).click();
  const title = page.getByLabel('Наименование услуги', {exact:true});
  const price = page.getByLabel('Стоимость', {exact:true});
  const buyer = page.getByRole('radio', {name:'Физическое лицо'});
  assert.equal(await title.inputValue(), '');
  assert.equal(await price.inputValue(), '');
  await title.fill(service);
  await price.fill(amount);
  await buyer.check();
  assert.equal(await title.inputValue(), service);
  assert.equal(await price.inputValue(), amount);
  assert(await buyer.isChecked());
}

async function simulate(browser, job) {
  const context = await browser.newContext({offline:true,serviceWorkers:'block'});
  const requests = [];
  await context.route('**/*', route => {
    requests.push(route.request().method());
    return route.abort();
  });
  try {
    const page = await context.newPage();
    page.setDefaultTimeout(3000);
    await page.setContent(fs.readFileSync(path.join(__dirname,'cabinet.html'),'utf8'));
    assert.equal(page.url(),'about:blank');
    await fillSale(page, job.service, job.amount);
    assert.equal(page.url(),'about:blank');
    await page.getByRole('button',{name:'Смоделировать готовый чек',exact:true}).click();
    const result = page.getByRole('status');
    const link = result.getByRole('link',{name:'Посмотреть чек',exact:true});
    const href = await link.getAttribute('href');
    assert.equal(await result.textContent(),job.amount+' ₽ Посмотреть чек');
    assert.match(href,/^https:\/\/lknpd\.nalog\.ru\/api\/v1\/receipt\/000000000000\/demo\d+\/print$/);
    assert.deepEqual(requests,[]);
    return {href, amount:job.amount, payment:job.payment};
  } finally { await context.close(); }
}
module.exports = {simulate};
