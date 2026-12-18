"""Exercise the real research UI with synthetic data; no hosted credentials."""
import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
from datetime import datetime,timedelta,timezone
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from demo import make_fixture
from engine import connect,init,ingest,evaluate
from paper_account import install
from validation.paper_fixture import fixture_config
from validation.rules_fixture import fixture_rules
from decision_policy import install as install_rules
from playwright.async_api import async_playwright


def seed(path):
    db=connect(path)
    try:
        init(db);records,config=make_fixture()
        assert ingest(db,records,'FIXTURE',expected=len(records))['status']=='COMPLETE'
        evaluate(db,config)
        effective=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()
        account=install(db,fixture_config(effective))
        install_rules(db,fixture_rules(account['policy']['id'],effective))
    finally:db.close()


def start(db,token=''):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    env={**os.environ,'M2_DB':str(db),'M2_API_TOKEN':token,'M2_ALLOWED_HOSTS':'127.0.0.1,localhost'}
    env.pop('M2_READ_DATABASE_URL',None);env.pop('M2_ANALYTICS_DATABASE_URL',None)
    process=subprocess.Popen([sys.executable,'-m','uvicorn','app:app','--host','127.0.0.1','--no-proxy-headers','--port',str(port)],cwd=ROOT,env=env)
    return process,f'http://127.0.0.1:{port}'


async def visit(page,url,server):
    async with httpx.AsyncClient(trust_env=False,timeout=1) as client:
        for attempt in range(50):
            if server.poll() is not None:
                raise RuntimeError('Research server exited during startup')
            try:
                response=await client.get(url+'/api/v1/access')
                if response.status_code not in (200,401):
                    raise RuntimeError('Research access readiness failed: '+str(response.status_code))
                break
            except httpx.TransportError:
                if attempt==49:raise
                await asyncio.sleep(.2)
    await page.goto(url,wait_until='domcontentloaded',timeout=15000)


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        database=Path(tmp)/'fixture.sqlite';seed(database)
        async with async_playwright() as p:
            browser=await p.chromium.launch(headless=True)
            page=await browser.new_page(viewport={'width':1280,'height':900})
            page.set_default_timeout(15000)
            errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
            server,url=start(database)
            try:
                await visit(page,url,server)
                await page.get_by_role('heading',name='Practice account — synthetic test',exact=True).wait_for()
                await page.get_by_text('Practice rules approved.',exact=False).wait_for()
                assert '100,000.00' in await page.locator('#paper-account-status').inner_text()
                assert not await page.get_by_role('heading',name='ACT · ROTATE — simulated decision').is_visible()
                await page.get_by_text('SYNTHETIC FIXTURE — example decision',exact=True).click()
                await page.get_by_role('heading',name='ACT · ROTATE — simulated decision').wait_for()
                await page.get_by_text('Hosted research unavailable',exact=True).wait_for()
                body=await page.locator('body').inner_text()
                assert 'RESEARCH ONLY' in body and 'SYNTHETIC FIXTURE' in body
                assert 'Hosted research unavailable' in body
                # Exercise mismatch presentation with a clearly synthetic API response.
                supported_liquidity=False
                async def synthetic_mismatch(route):
                    await route.fulfill(json={'status':'CURRENT','current_outcome':'CONDITIONAL' if supported_liquidity else 'REJECT','record':{
                        'reason':'Liquidity supported; volume warning retained' if supported_liquidity else 'Independent price or trading-volume check failed',
                        'window':{'expires_at':datetime.now(timezone.utc).isoformat()},
                        'source_prices':{'independent_comparison':{'status':'MISMATCH','volume_signal_eligible':False,'instruments':[{
                            'instrument':'XNGS:AAPL','sessions_checked':84,
                            'close_mismatch_sessions':[], 'volume_mismatch_sessions':['2026-12-17'],
                            'liquidity':{'status':'PASS' if supported_liquidity else 'UNVERIFIED','sessions':20},
                            'missing_reference_sessions':[]}]}}}})
                await page.route('**/api/v1/paper-source-review',synthetic_mismatch)
                await page.reload(wait_until='domcontentloaded')
                await page.get_by_text('Independent daily-data comparison: mismatch',exact=True).wait_for()
                await page.get_by_text('XNGS:AAPL · Closing prices matched 84/84 · Trading volumes matched 83/84',exact=True).wait_for()
                supported_liquidity=True
                await page.reload(wait_until='domcontentloaded')
                await page.get_by_text('Source paper review: CONDITIONAL · current',exact=True).wait_for()
                await page.get_by_text('XNGS:AAPL · Both sources meet the approved liquidity floor over the same 20 sessions.',exact=True).wait_for()
                await page.get_by_text('Volume differences remain recorded. Volume-based signals are disabled.',exact=True).wait_for()
                await page.screenshot(path=str(ROOT/'ui_desktop.png'),full_page=True)
                await page.set_viewport_size({'width':390,'height':844})
                await page.screenshot(path=str(ROOT/'ui_mobile.png'),full_page=True)
                assert not await page.evaluate('document.documentElement.scrollWidth > window.innerWidth')
                await page.get_by_text('SYNTHETIC FIXTURE — example decision',exact=True).click()
                await page.get_by_text('Decision evidence IDs and configuration hash',exact=True).click()
                await page.locator('a[href^="/api/v1/evidence/"]').first.click()
                await page.get_by_role('heading',name='Research record',exact=True).wait_for()
                assert not await page.evaluate('document.documentElement.scrollWidth > window.innerWidth')
                await page.unroute('**/api/v1/paper-source-review',synthetic_mismatch)
            finally:
                server.terminate();server.wait(timeout=5)
            token=secrets.token_urlsafe(32)
            server,url=start(database,token)
            try:
                await visit(page,url,server)
                await page.get_by_label('Access token',exact=True).wait_for(state='visible')
                await page.get_by_label('Access token',exact=True).fill(token)
                await page.get_by_role('button',name='Open research desk').click()
                await page.get_by_role('heading',name='Practice account — synthetic test',exact=True).wait_for()
                await page.get_by_text('SYNTHETIC FIXTURE — example decision',exact=True).click()
                await page.get_by_role('heading',name='ACT · ROTATE — simulated decision').wait_for()
                assert await page.get_by_label('Access token',exact=True).input_value()==''
                assert token not in await page.content()
                assert not await page.evaluate('Object.keys(localStorage).length || Object.keys(sessionStorage).length')
                await page.get_by_text('Decision evidence IDs and configuration hash',exact=True).click()
                await page.locator('a[href^="/api/v1/evidence/"]').first.click()
                await page.get_by_role('heading',name='Research record',exact=True).wait_for()
                assert not await page.evaluate('document.documentElement.scrollWidth > window.innerWidth')
            finally:
                server.terminate();server.wait(timeout=5)
            assert not errors,errors
            report=dict(status='PASS',desktop=True,mobile=True,mode_visible=True,source_failure_visible=True,
                        practice_account=True,approved_rules_visible=True,synthetic_example_collapsed_by_default=True,
                        independent_mismatch_visible=True,liquidity_warning_visible=True,mismatch_display_data='SYNTHETIC_API_RESPONSE',
                        evidence_links=True,token_flow=True,token_not_persisted_in_browser=True,
                        page_errors=errors,horizontal_overflow=False,browser_version=browser.version,
                        data_mode='SYNTHETIC_FIXTURE',public_app_deployed=False)
            (ROOT/'ui_validation_receipt.json').write_text(json.dumps(report,indent=2))
            print('BROWSER_RESULT '+json.dumps(report,separators=(',',':')))
            await browser.close()


if __name__=='__main__':
    asyncio.run(run())
