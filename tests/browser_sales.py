"""Browser checks for dealer filters, dates, colors, PNG snapshot and XLSX export."""
from pathlib import Path
import sys
from threading import Thread
from unittest.mock import patch
from datetime import date
from decimal import Decimal
from math import ceil
from io import BytesIO
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from flask import request
from playwright.sync_api import sync_playwright, expect
from werkzeug.serving import make_server
from api import index, portal, sales
from test_portal import FakeStore


def fixture_report(start, end):
    rows=[]
    for dealer in sales.SALES_UPDATE_DEALERS:
        for n in range(1,13):
            rows.append(sales.ratios({'dealer':dealer,'market':f'{dealer.upper()} {1 if n<7 else 2}',
                'store':f'{dealer.upper()} STORE {n:02}', 'store_id':str(n),'stale':False,
                'new_activation':n%4,'upgrade':n%2,'reactivation':0,'bts':0,'hsi':0,
                'accessory':Decimal(str(n*12.5)),'total_boxes':n%4+n%2,'qpay':n}))
    dealer=request.args.get('dealer','');market=request.args.get('market','');sid=request.args.get('store','')
    if dealer: rows=[r for r in rows if r['dealer']==dealer]
    markets=sorted({r['market'] for r in rows})
    if market: rows=[r for r in rows if r['market']==market]
    stores=[{'id':r['dealer']+':'+r['store_id'],'name':r['store']} for r in rows]
    if sid: rows=[r for r in rows if r['dealer']+':'+r['store_id']==sid]
    return {'rows':rows,'metric_fills':sales.metric_fills(rows),'totals':sales.ratios({k:sum(r[k] for r in rows) for k in sales.METRICS}),
            'dealers':[{'name':d,'color':c} for d,c in sales.COLORS.items() if d in sales.SALES_UPDATE_DEALERS],
            'markets':markets,'stores':stores,'start':start.isoformat(),'end':end.isoformat(),
            'today':sales.today().isoformat(),'updated_at':'2026-09-26T17:41:00+00:00',
            'coverage':{'complete':len(sales.SALES_UPDATE_DEALERS),'expected':len(sales.SALES_UPDATE_DEALERS),'retained':0,'errors':[]}}


def main():
    fake=FakeStore();server=make_server('127.0.0.1',0,index.app,threaded=True)
    origin=f'http://127.0.0.1:{server.server_port}'
    with patch.object(portal,'db',fake.db),patch.object(portal,'auth',fake.auth),patch.object(sales,'report_data',fixture_report):
        Thread(target=server.serve_forever,daemon=True).start()
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch()
                ctx=browser.new_context(viewport={'width':1536,'height':1000},permissions=['clipboard-read','clipboard-write'])
                page=ctx.new_page();errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
                page.goto(origin+'/internal')
                page.locator('#login-username').fill('Mahee');page.locator('#login-password').fill('TestPass123')
                page.locator('#login-form button[type=submit]').click()
                expect(page.locator('#sales-count')).to_have_text(f'{12 * len(sales.SALES_UPDATE_DEALERS)} STORES')
                expect(page.locator('#sales-stat-boxes')).to_have_text(str(24 * len(sales.SALES_UPDATE_DEALERS)))
                assert page.locator('#sales-dealer option[value=AMQ], #sales-dealer option[value=California]').count() == 0
                assert page.evaluate("getComputedStyle(document.querySelector('.sidebar')).backgroundColor") == 'rgb(16, 31, 50)'
                page.screenshot(path=str(ROOT/'test-results/portal-sales-overview.png'),full_page=True)
                expect(page.locator('#sales-table th').first).to_have_text('Dealer')
                assert page.locator('#sales-table tbody tr').first.bounding_box()['height'] <= 48
                before=page.locator('.main').bounding_box()['width']
                page.locator('#sidebar-toggle').click()
                expect(page.locator('#workspace-sidebar')).to_be_hidden()
                assert page.locator('.main').bounding_box()['width'] > before + 150
                page.reload()
                expect(page.locator('#sales-count')).to_have_text(f'{12 * len(sales.SALES_UPDATE_DEALERS)} STORES')
                expect(page.locator('#workspace-sidebar')).to_be_hidden()
                page.locator('#sidebar-toggle').click()
                expect(page.locator('#workspace-sidebar')).to_be_visible()
                page.locator('#sales-dealer-trigger').click()
                page.get_by_role('combobox',name='Search dealer').fill('arm')
                expect(page.locator('#sales-dealer-options [role=option]')).to_have_count(1)
                page.get_by_role('combobox',name='Search dealer').press('Enter')
                expect(page.locator('#sales-count')).to_have_text('12 STORES')
                expect(page.locator('#sales-dealer-trigger')).to_contain_text('ARM')
                page.locator('#sales-market-trigger').click()
                page.get_by_role('combobox',name='Search market').fill('not a market')
                expect(page.locator('#sales-market-menu')).to_contain_text('No matches')
                page.get_by_role('combobox',name='Search market').press('Escape')
                expect(page.locator('#sales-market-trigger')).to_be_focused()
                backgrounds=[]
                for dealer in sales.SALES_UPDATE_DEALERS:
                    page.locator('#sales-dealer').select_option(dealer)
                    expect(page.locator('#sales-count')).to_have_text('12 STORES')
                    expect(page.locator('#sales-table tbody tr').first).to_contain_text(dealer.upper()+' STORE')
                    page.wait_for_timeout(300)
                    backgrounds.append(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--sales-accent')"))
                assert len(set(backgrounds))==len(sales.SALES_UPDATE_DEALERS)
                page.locator('#sales-dealer').select_option('Connect')
                expect(page.locator('#sales-table tbody tr').first).to_contain_text('CONNECT STORE')
                snapshot_details=page.evaluate('''() => {
                    const labels=[],fonts=new Set(),orig=CanvasRenderingContext2D.prototype.fillText;
                    const tableBottom=164+54+document.querySelectorAll('#sales-table tbody tr').length*52+60;
                    CanvasRenderingContext2D.prototype.fillText=function(text,x,y,...args){labels.push(text);if(y>=164&&y<tableBottom)fonts.add(this.font);return orig.call(this,text,x,y,...args)};
                    try { const c=salesDashboard.snapshot();return {width:c.width,height:c.height,title:labels[0],fonts:[...fonts]}; }
                    finally { CanvasRenderingContext2D.prototype.fillText=orig; }
                }''')
                assert snapshot_details['width']==1920
                assert snapshot_details['height']==ceil((342+12*52)*1920/2112)
                assert 'ALL MARKETS' in snapshot_details['title']
                assert len(snapshot_details['fonts'])==1
                colors=page.evaluate('''() => {
                    const rows=[...document.querySelectorAll('#sales-table tbody tr')];
                    const canvas=salesDashboard.snapshot(),ctx=canvas.getContext('2d');
                    const scale=canvas.width/2112;
                    return [9,12].map((col,index)=>({
                        table:rows.map(row=>getComputedStyle(row.cells[col]).backgroundColor),
                        snapshot:[...ctx.getImageData(Math.floor((index?1917:1500)*scale),Math.floor(250*scale),1,1).data].slice(0,3)
                    }));
                }''')
                for column in colors:
                    assert len(set(column['table'])) > 3
                    assert 'rgb(233, 129, 129)' in column['table']
                    assert 'rgb(128, 231, 127)' in column['table']
                    assert column['table'][0] == 'rgb('+', '.join(map(str,column['snapshot']))+')'
                page.screenshot(path=str(ROOT/'test-results/sales-desktop.png'),full_page=True)
                expect(page.locator('#page-sales .sales-filters select[multiple]')).to_have_count(0)
                page.locator('#sales-market-trigger').click()
                page.screenshot(path=str(ROOT/'test-results/sales-dropdown.png'),full_page=True)
                page.get_by_role('option',name='CONNECT 1',exact=True).click()
                expect(page.locator('#sales-market-menu')).to_be_hidden()
                expect(page.locator('#sales-count')).to_have_text('6 STORES')
                page.locator('#sales-store').select_option('Connect:1')
                expect(page.locator('#sales-count')).to_have_text('1 STORES')
                page.locator('#sales-market-trigger').click()
                page.get_by_role('option',name='CONNECT 2',exact=True).click()
                expect(page.locator('#sales-market-menu')).to_be_hidden()
                expect(page.locator('#sales-count')).to_have_text('6 STORES')
                expect(page.locator('#sales-market-trigger')).to_have_text('CONNECT 2')
                expect(page.locator('#sales-market option:checked')).to_have_count(1)
                expect(page.locator('#sales-store-trigger')).to_have_text('All Stores')
                expect(page.locator('#sales-table caption')).to_contain_text('CONNECT 2')
                expect(page.locator('#sales-table tbody td:nth-child(2)')).to_have_text(['CONNECT 2']*6)
                expect(page.locator('#sales-stat-boxes')).to_have_text('12')
                expect(page.locator('#sales-store option')).to_have_count(7)
                with page.expect_download() as market_download:
                    page.locator('#sales-excel').click()
                market_sheet=load_workbook(BytesIO(market_download.value.path().read_bytes())).active
                assert market_sheet.max_row==8
                assert {market_sheet.cell(n,2).value for n in range(2,8)}=={'CONNECT 2'}
                labels=page.evaluate('''() => {const labels=[];const orig=CanvasRenderingContext2D.prototype.fillText;
                    CanvasRenderingContext2D.prototype.fillText=function(text,...rest){labels.push(text);return orig.call(this,text,...rest)};
                    try {salesDashboard.snapshot();return labels;} finally {CanvasRenderingContext2D.prototype.fillText=orig;}}''')
                assert 'CONNECT 2' in labels[0] and 'CONNECT 1' not in labels[0]
                with page.expect_response('**/api/internal/sales?*'):
                    page.locator('#sales-reload').click()
                expect(page.locator('#sales-market-trigger')).to_have_text('CONNECT 2')
                page.locator('#sales-market-trigger').click()
                expect(page.locator('#sales-market-options [aria-selected=true]')).to_have_text('CONNECT 2')
                page.get_by_role('option',name='All Markets',exact=True).click()
                expect(page.locator('#sales-count')).to_have_text('12 STORES')
                expect(page.locator('#sales-market-trigger')).to_contain_text('All Markets')
                page.locator('#sales-market-trigger').click()
                search=page.get_by_role('combobox',name='Search market')
                search.fill('CONNECT 1');search.press('Enter')
                expect(page.locator('#sales-count')).to_have_text('6 STORES')
                expect(page.locator('#sales-market-menu')).to_be_hidden()
                expect(page.locator('#sales-market-trigger')).to_be_focused()
                page.locator('#sales-store').select_option('Connect:1')
                expect(page.locator('#sales-count')).to_have_text('1 STORES')
                with page.expect_download() as download:
                    page.locator('#sales-excel').click()
                download.value.save_as(str(ROOT/'test-results/sales-filtered.xlsx'))
                labels=page.evaluate('''() => {const labels=[];const orig=CanvasRenderingContext2D.prototype.fillText;
                    CanvasRenderingContext2D.prototype.fillText=function(text,...rest){labels.push(text);return orig.call(this,text,...rest)};
                    salesDashboard.snapshot();CanvasRenderingContext2D.prototype.fillText=orig;return labels;}''')
                assert 'DEALER' not in labels and 'MARKET' in labels
                assert 'CONNECT 1' in labels[0]
                page.locator('#sales-copy').click()
                expect(page.locator('#sales-message')).to_contain_text('Snapshot copied')
                assert page.evaluate("async()=> (await navigator.clipboard.read())[0].types.includes('image/png')")
                assert page.evaluate("async()=> {const item=(await navigator.clipboard.read())[0];const bitmap=await createImageBitmap(await item.getType('image/png'));const size=[bitmap.width,bitmap.height];bitmap.close();return size;}")==[1920,ceil((342+52)*1920/2112)]
                page.locator('#sales-period').select_option('month')
                expect(page.locator('#sales-range-badge')).to_contain_text('1,')
                page.locator('#sales-dealer').select_option('ARM')
                expect(page.locator('#sales-count')).to_have_text('12 STORES')
                assert page.locator('#sales-market').input_value()==''
                assert page.locator('#sales-store').input_value()==''
                page.set_viewport_size({'width':390,'height':844})
                expect(page.locator('#workspace-sidebar')).to_be_hidden()
                page.locator('#sales-dealer-trigger').click()
                menu=page.locator('#sales-dealer-menu').bounding_box()
                assert menu['x'] >= 0 and menu['x']+menu['width'] <= 390
                page.get_by_role('combobox',name='Search dealer').press('Escape')
                for market in ('ARM 1', 'ARM 2'):
                    page.locator('#sales-market-trigger').click()
                    page.get_by_role('option',name=market,exact=True).click()
                    expect(page.locator('#sales-market-menu')).to_be_hidden()
                    expect(page.locator('#sales-market-trigger')).to_have_text(market)
                    expect(page.locator('#sales-table tbody td:nth-child(2)')).to_have_text([market]*6)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(ROOT/'test-results/sales-mobile.png'),full_page=True)
                page.locator('#sidebar-toggle').click()
                expect(page.locator('#workspace-sidebar')).to_be_visible()
                page.locator('#sidebar-close').press('Escape')
                expect(page.locator('#workspace-sidebar')).to_be_hidden()
                page.locator('#sidebar-toggle').click()
                page.locator('#logout').click();expect(page.locator('#login')).to_be_visible()
                assert page.locator('#sales-table tbody tr').count()==0
                assert not errors,errors
                browser.close()
                print('Sales browser checks passed: filters, active dealer accents, dates, XLSX, PNG clipboard without Dealer, mobile layout, logout cleanup.')
        finally:server.shutdown()


if __name__=='__main__':main()
