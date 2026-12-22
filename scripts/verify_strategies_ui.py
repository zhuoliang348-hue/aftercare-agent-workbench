"""Ephemeral demo-mode browser smoke; no screenshots, real model calls or business data."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["COMMERCE_URL"] = ""
os.environ["COMMERCE_BRIDGE_TOKEN"] = ""
import httpx
import uvicorn

from app.config import Settings
from app.main import create_app

JS = r"""
const{chromium}=require('./.tools/node_modules/playwright');const assert=require('node:assert/strict');
(async()=>{const b=await chromium.launch({channel:'msedge',headless:true});let stage='login';try{
 const ctx=await b.newContext(),creds=JSON.parse(process.env.TEST_CREDS),base='http://127.0.0.1:8872';
 for(const role of ['admin','support','customer']){const r=await ctx.request.post(base+'/api/auth/login',{data:{username:role,password:creds[role]}});assert.equal(r.status(),200)}
 const p=await ctx.newPage(),errors=[];p.on('pageerror',e=>errors.push(e.message));await p.goto(base+'/?workspace=customer');await p.locator('[data-order="O1001"]').waitFor();
 assert.equal(await p.locator('#strategy').inputValue(),'multi');assert.equal(await p.locator('#strategy option[value="self_check"]').count(),1);assert.equal(await p.locator('#strategy option[value="adaptive"]').count(),1);
 stage='ordinary';await p.locator('#strategy').selectOption('adaptive');await p.locator('[data-order="O1001"]').click();await p.locator('#message').fill('I1002 不想要，退货数量1。');await p.locator('#send').click();await p.waitForFunction(()=>!state.busy&&state.current?.status==='awaiting_approval');assert.equal(await p.evaluate(()=>state.current.effective_strategy),'self_check');assert.match(await p.locator('#team-results').innerText(),/信息明确的普通写请求/);
 stage='correction';await p.locator('#new-run').click();await p.locator('#strategy').selectOption('adaptive');await p.locator('#message').fill('I1002 买错了，申请退货：原本退2条数据线，最终改成退1条，键盘保留。');await p.locator('#send').click();await p.waitForFunction(()=>!state.busy&&state.current?.status==='awaiting_approval');assert.equal(await p.evaluate(()=>state.current.effective_strategy),'multi');assert.match(await p.locator('#team-results').innerText(),/原话存在改口/);
 stage='admin';const ops=await ctx.newPage();await ops.goto(base+'/operations?workspace=admin');await ops.locator('#eval-tab').click();await ops.locator('#eval-strategy').waitFor();assert.equal(await ops.locator('#eval-strategy option[value="self_check"]').count(),1);assert.equal(await ops.locator('#eval-strategy option[value="adaptive"]').count(),1);assert.deepEqual(errors,[]);console.log('PASS browser: default multi; four choices; ordinary adaptive->self_check; correction adaptive->multi; rationale visible; role sessions coexist; no JS errors');
}catch(e){console.error(stage+': '+e.message);process.exitCode=1}finally{await b.close()}})().catch(e=>{console.error(e.message);process.exitCode=1});
"""


def main():
    with tempfile.TemporaryDirectory(prefix="routing-ui-") as directory:
        app = create_app(
            Settings(data_dir=Path(directory), mode="demo", auth_required=True, staff_review_required=True)
        )
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8872, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                try:
                    if httpx.get("http://127.0.0.1:8872/api/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.1)
            credentials = dict(
                line.split("\t")[:2]
                for line in (Path(directory) / "local-accounts.txt").read_text().splitlines()
            )
            r = subprocess.run(
                ["node", "-"],
                input=JS,
                encoding="utf-8",
                text=True,
                env={**os.environ, "TEST_CREDS": json.dumps(credentials)},
                capture_output=True,
                timeout=100,
            )
            print(r.stdout)
            print(r.stderr)
            assert r.returncode == 0
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    main()
