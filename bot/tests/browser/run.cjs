const {chromium} = require('playwright');
const {spawn} = require('node:child_process');
const {createInterface} = require('node:readline');
const path = require('node:path');
const {simulate} = require('./driver.cjs');
const assert = require('node:assert/strict');

async function main(){
  const root=path.resolve(__dirname,'../..');
  const browser=await chromium.launch({headless:true, executablePath:process.env.LOCAL_CHROMIUM || undefined});
  const proc=spawn('docker',['--context','desktop-linux','run','--rm','--pull','never','-i',
    '--network','none','--read-only','--tmpfs','/tmp','--env-file','.env.test',
    '-e','DOBBY_DB_TESTS=0','-e','NPD_ALLOW_SUBMISSION=no','-e','PYTHONDONTWRITEBYTECODE=1',
    ...['src','tests','assets'].flatMap(d=>['-v',path.join(root,d)+':/opt/remnashop/'+d+':ro']),
    '--entrypoint','python','starterkit-local-preview:28debcc','-u','-m','tests.browser.scenario'],
    {cwd:root,stdio:['pipe','pipe','inherit']});
  const exit=new Promise((resolve,reject)=>{proc.on('exit',resolve);proc.on('error',reject);});
  const timer=setTimeout(()=>proc.kill(),60000);
  let count=0;
  try {
    for await(const line of createInterface({input:proc.stdout})){
      if(!line.startsWith('SALE ')){console.log(line);continue;}
      const job=JSON.parse(line.slice(5));
      const answer=await simulate(browser,job);
      count++;
      proc.stdin.write(JSON.stringify(answer)+'\n');
    }
    assert.equal(await exit,0);
    assert.equal(count,4);
    console.log('OK · 4 браузерных сценария, внешних запросов страницы нет');
  } finally {
    clearTimeout(timer);
    proc.stdin.end();
    await browser.close();
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
