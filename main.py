import os, threading, requests, time, json, asyncio
from flask import Flask
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler
from datetime import datetime, timezone, timedelta, date

BOT_TOKEN=os.getenv("BOT_TOKEN","").strip(); PORT=int(os.getenv("PORT","10000"))
WAT=timezone(timedelta(hours=1)); PAPER_LIMIT=10
app=Flask(__name__); DATA_DIR="/data" if os.path.exists("/data") else "/tmp"
PAPER_FILE=f"{DATA_DIR}/xau_paper.json"; CHAT_FILE=f"{DATA_DIR}/xau_chat.json"; ALERT_FILE=f"{DATA_DIR}/xau_alert.json"
LOCK=threading.Lock(); SCAN_LOCK=threading.Lock(); CACHE={}; PRICE_CACHE={}
HEADERS={"User-Agent":"SKELLY-XAU-V1.1"}

def load_json(p,d):
    try:
        if os.path.exists(p):
            with LOCK:
                with open(p) as f: return json.load(f)
    except: pass
    return d
def save_json(p,data):
    try:
        with LOCK:
            with open(p+".tmp",'w') as f: json.dump(data,f)
            os.replace(p+".tmp",p)
    except: pass
def get_paper():
    p=load_json(PAPER_FILE,{"count":0,"wins":0,"losses":0,"open":None,"next_id":1}); p.setdefault("next_id",1); return p
def save_chat(c): save_json(CHAT_FILE,{"id":c})
def get_chat(): return load_json(CHAT_FILE,{}).get("id")
@app.get("/")
def home(): return "SKELLY XAU V1.1 LIVE",200
@app.get("/health")
def health(): return "OK XAU V1.1",200

def session_gate():
    now=datetime.now(WAT); m=now.hour*60+now.minute
    if 585<=m<750: return True,f"London {now:%H:%M} WAT"
    if 915<=m<1170: return True,f"New York {now:%H:%M} WAT"
    return False,f"Outside London/NY {now:%H:%M} WAT"

def get_klines(interval):
    if interval in CACHE and time.time()-CACHE[interval][0]<120: return CACHE[interval][1]
    for url in ["https://data-api.binance.vision/api/v3/klines","https://api.binance.com/api/v3/klines"]:
        try:
            r=requests.get(url,params={"symbol":"PAXGUSDT","interval":interval,"limit":200},headers=HEADERS,timeout=6).json()
            if isinstance(r,list) and len(r)>=70:
                kl=[{"o":float(x[1]),"h":float(x[2]),"l":float(x[3]),"c":float(x[4]),"v":float(x[5]),"t":int(x[0])} for x in r]
                CACHE[interval]=(time.time(),kl); return kl
        except Exception as e: print("KLINES",interval,e)
    return []
def get_paxg_price():
    if "paxg" in PRICE_CACHE and time.time()-PRICE_CACHE["paxg"][0]<30: return PRICE_CACHE["paxg"][1]
    for url in ["https://data-api.binance.vision/api/v3/ticker/price","https://api.binance.com/api/v3/ticker/price"]:
        try:
            r=requests.get(url,params={"symbol":"PAXGUSDT"},headers=HEADERS,timeout=5).json()
            if "price" in r:
                PRICE_CACHE["paxg"]=(time.time(),float(r["price"])); return float(r["price"])
        except: pass
    kl=get_klines("5m"); return kl[-1]["c"] if kl else None
def get_price():
    # Real spot XAU price to match Exness, cached 30s
    if "spot" in PRICE_CACHE and time.time()-PRICE_CACHE["spot"][0]<30: return PRICE_CACHE["spot"][1]
    try:
        r=requests.get("https://api.gold-api.com/price/XAU",headers=HEADERS,timeout=6).json()
        price=float(r.get("price") or r.get("price_gram_24k") or 0)
        if price>1000:
            PRICE_CACHE["spot"]=(time.time(),price); return price
    except Exception as e: print("SPOT",e)
    return get_paxg_price()
def ema(a,p):
    if len(a)<p: return sum(a)/len(a) if a else 0
    k=2/(p+1); e=sum(a[:p])/p
    for x in a[p:]: e=(x-e)*k+e
    return e
def sma(a,p): return sum(a[-p:])/p if len(a)>=p else sum(a)/len(a)
def rsi_series(c,p=14):
    g=[0]*len(c); l=[0]*len(c)
    for i in range(1,len(c)):
        d=c[i]-c[i-1]; g[i]=d if d>0 else 0; l[i]=-d if d<0 else 0
    ag=sum(g[1:p+1])/p; al=sum(l[1:p+1])/p; out=[50]*len(c)
    for i in range(p,len(c)):
        if i>p: ag=(ag*(p-1)+g[i])/p; al=(al*(p-1)+l[i])/p
        out[i]=75 if al==0 else 100-(100/(1+ag/al))
    return out
def atr_calc(kl):
    tr=[max(kl[i]["h"]-kl[i]["l"],abs(kl[i]["h"]-kl[i-1]["c"]),abs(kl[i]["l"]-kl[i-1]["c"])) for i in range(1,len(kl))]
    return sum(tr[-14:])/14 if tr else 0
def adx_calc(kl):
    try:
        h=[k["h"] for k in kl]; l=[k["l"] for k in kl]; c=[k["c"] for k in kl]; tr=[]; pd=[]; md=[]
        for i in range(1,len(kl)):
            up=h[i]-h[i-1]; dn=l[i-1]-l[i]; pd.append(up if up>dn and up>0 else 0); md.append(dn if dn>up and dn>0 else 0)
            tr.append(max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])))
        a=sum(tr[-14:])/14; pdi=100*sum(pd[-14:])/14/a; mdi=100*sum(md[-14:])/14/a
        return max(8,min(65,100*abs(pdi-mdi)/(pdi+mdi))) if a and pdi+mdi else 14
    except: return 14
def get_trend(kl):
    c=[k["c"] for k in kl]; e20=ema(c,20); e50=ema(c,50)
    if c[-1]>e20 and e20>e50: return "BUY"
    if c[-1]<e20 and e20<e50: return "SELL"
    return "NEUTRAL"
def chart(kl): return "".join("🟩" if k["c"]>k["o"] else "🟥" if k["c"]<k["o"] else "🟨" for k in kl[-10:])

def analyze():
    ok,session=session_gate()
    if not ok: return None,session
    k5=get_klines("5m"); k15=get_klines("15m"); k1h=get_klines("1h")
    if len(k5)<90 or len(k15)<70 or len(k1h)<70: return None,"DATA FAIL PAXG"
    a5,a15,a1h=k5[:-1],k15[:-1],k1h[:-1]
    t1h=get_trend(a1h); t15=get_trend(a15)
    if t1h=="NEUTRAL": return None,"1H neutral"
    if t15!=t1h: return None,f"15M {t15} no agree 1H {t1h}"
    d=t1h; c5=[k["c"] for k in a5]; h=[k["h"] for k in a5]; l=[k["l"] for k in a5]
    rs=rsi_series(c5); r5=rs[-1]; r15=rsi_series([k["c"] for k in a15])[-1]
    if d=="BUY" and not (40<=r5<=58 and rs[-1]>=rs[-3]): return None,f"RSI 5M {r5:.0f}"
    if d=="SELL" and not (42<=r5<=60 and rs[-1]<=rs[-3]): return None,f"RSI 5M {r5:.0f}"
    ph=max(h[-13:-1]); pl=min(l[-13:-1]); curr=c5[-1]
    sweep=(l[-2]<pl and curr>pl) if d=="BUY" else (h[-2]>ph and curr<ph)
    bos=curr>ph if d=="BUY" else curr<pl
    if not (sweep or bos): return None,"No sweep/BOS 5M"
    atr=atr_calc(a5); e20=ema(c5,20); ema_dist=abs(curr-e20)/atr if atr else 9
    if ema_dist>0.85: return None,f"Chase EMA {ema_dist:.2f}ATR"
    fvg=(l[-1]>h[-3]) if d=="BUY" else (h[-1]<l[-3])
    vol=[k["v"] for k in a5]; avg=sma(vol,20)
    if vol[-1]<avg*0.9: return None,f"Volume x{vol[-1]/avg:.1f}"
    adx=adx_calc(a15)
    if adx<14 or adx>48: return None,f"ADX {adx:.0f}"
    checks_for=[f"1H {t1h} agrees",f"15M {t15} agrees",f"Session {session}"]
    checks_against=[]
    if sweep: checks_for.append("5M liquidity sweep + reclaim")
    else: checks_against.append("BOS entry, no sweep")
    if fvg: checks_for.append("5M FVG present")
    else: checks_against.append("No FVG")
    if vol[-1]>avg*1.2: checks_for.append(f"Volume strong x{vol[-1]/avg:.1f}")
    else: checks_against.append(f"Volume only x{vol[-1]/avg:.1f}")
    if 18<=adx<=38: checks_for.append(f"ADX {adx:.0f} healthy")
    else: checks_against.append(f"ADX {adx:.0f} outside ideal")
    if 44<=r5<=56: checks_for.append(f"RSI 5M {r5:.0f} pullback zone")
    else: checks_against.append(f"RSI 5M {r5:.0f} not ideal")
    if ema_dist<=0.5: checks_for.append(f"EMA dist {ema_dist:.2f}ATR good location")
    else: checks_against.append(f"EMA dist {ema_dist:.2f}ATR stretched")
    checklist=len(checks_for)-len(checks_against)
    if checklist<3: return None,f"Checklist {checklist:+d}"
    paxg=get_paxg_price() or curr; price=get_price() or paxg; offset=price-paxg
    if d=="BUY":
        sl_paxg=min(l[-11:-1])-atr*0.4
        if paxg-sl_paxg<2.5: sl_paxg=paxg-2.5
        if paxg-sl_paxg>8: sl_paxg=paxg-8
        risk=paxg-sl_paxg; sl=price-risk; tp1,tp2,tp3=price+risk*1.2,price+risk*2,price+risk*3
    else:
        sl_paxg=max(h[-11:-1])+atr*0.4
        if sl_paxg-paxg<2.5: sl_paxg=paxg+2.5
        if sl_paxg-paxg>8: sl_paxg=paxg+8
        risk=sl_paxg-paxg; sl=price+risk; tp1,tp2,tp3=price-risk*1.2,price-risk*2,price-risk*3
    return {"dir":d,"entry":price,"sl":sl,"tp1":tp1,"tp2":tp2,"tp3":tp3,"risk":risk,"offset":offset,"rsi5":r5,"rsi15":r15,"adx":adx,"checklist":checklist,"checks_for":checks_for,"checks_against":checks_against,"trend15":t15,"trend1h":t1h,"session":session,"chart5":chart(a5),"chart15":chart(a15),"vol":vol[-1]/avg if avg else 1,"ema_dist":ema_dist,"candle_t":a5[-1]["t"]},"OK"

def kb():
    p=get_paper()
    return InlineKeyboardMarkup([[InlineKeyboardButton('🥇 SCAN GOLD V1.1',callback_data="SCAN")],[InlineKeyboardButton('👀 MONITOR',callback_data="MON"),InlineKeyboardButton(f'📝 {p["count"]}/{PAPER_LIMIT} {p["wins"]}W/{p["losses"]}L',callback_data="DAILY")],[InlineKeyboardButton('🔄 RESET PAPER',callback_data="RESET")]])
async def setup_menu(a):
    try: await a.bot.set_my_commands([BotCommand("start","🥇 XAU V1.1"),BotCommand("scan","⚡ SCAN GOLD"),BotCommand("monitor","👀 MONITOR"),BotCommand("price","💰 PRICE"),BotCommand("reset","🔄 RESET")])
    except: pass
def send_msg(cid,text,markup=None):
    try:
        p={"chat_id":cid,"text":text}
        if markup: p["reply_markup"]=markup.to_dict()
        requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",json=p,timeout=10,proxies={"http":None,"https":None})
    except Exception as e: print("SEND",e)
def r_value(o,price):
    risk=abs(o["entry"]-o["sl"])
    return ((price-o["entry"])/risk if o["dir"]=="BUY" else (o["entry"]-price)/risk) if risk else 0
def r_bar(r):
    pos=max(0,min(10,int((r+1)/2.2*10))); return "🔴"+"━"*pos+"●"+"━"*(10-pos)+"🟢"
def send_signal(cid,best,auto=False):
    paper=get_paper()
    if paper.get("open") or paper["count"]>=PAPER_LIMIT: return False
    key=f"XAU_{best['dir']}_{best['candle_t']}"
    if load_json(ALERT_FILE,{}).get("key")==key: return False
    best["signal_id"]=f"G{paper.get('next_id',1):03d}"; best["r_alerts"]=[]
    paper["next_id"]=paper.get("next_id",1)+1; paper["open"]=best; save_json(PAPER_FILE,paper); save_json(ALERT_FILE,{"key":key})
    lot=max(0.01,round(2.0/best["risk"],2))
    for_txt="\n".join("✅ "+x for x in best["checks_for"])
    against_txt="\n".join("⚠️ "+x for x in best["checks_against"]) or "⚠️ None"
    send_msg(cid,f"{'🤖 AUTO! ' if auto else ''}🥇 #{best['signal_id']} XAUUSD {best['dir']} PAPER {paper['count']+1}/{PAPER_LIMIT}\n📋 Checklist {best['checklist']:+d}\n🕐 {best['session']}\n🎯 Entry {best['entry']:.2f} spot\n🛡️ SL {best['sl']:.2f} risk ${best['risk']:.2f} = -1R\n💰 TP1 {best['tp1']:.2f} +1.2R\n💰 TP2 {best['tp2']:.2f} +2R\n💰 TP3 {best['tp3']:.2f} +3R\n📐 Suggested lot for ~$2 risk: {lot:.2f}\n🔧 Spot offset {best.get('offset',0):+.2f}\n\nFOR:\n{for_txt}\n\nAGAINST:\n{against_txt}\n\n5M {best['chart5']} RSI {best['rsi5']:.0f}\n15M {best['chart15']} RSI {best['rsi15']:.0f} ADX {best['adx']:.0f}\n\n⚠️ Compare entry with Exness first. Paper only.",kb()); return True
def check_paper(cid):
    paper=get_paper(); o=paper.get("open")
    if not o: return
    price=get_price()
    if not price: return
    r=r_value(o,price)
    for level in [0.5,1.0,1.5,2.0]:
        if r>=level and level not in o.get("r_alerts",[]):
            o.setdefault("r_alerts",[]).append(level); paper["open"]=o; save_json(PAPER_FILE,paper)
            send_msg(cid,f"📈 #{o.get('signal_id','G???')} XAUUSD {o['dir']} Live {r:+.2f}R\n{r_bar(r)}\nEntry {o['entry']:.2f} Now {price:.2f} TP1 {o['tp1']:.2f} SL {o['sl']:.2f}")
    hit=None
    if o["dir"]=="BUY" and price>=o["tp1"]: hit="TP1 ✅"
    if o["dir"]=="BUY" and price<=o["sl"]: hit="SL ❌"
    if o["dir"]=="SELL" and price<=o["tp1"]: hit="TP1 ✅"
    if o["dir"]=="SELL" and price>=o["sl"]: hit="SL ❌"
    if hit:
        paper["count"]+=1; paper["wins"]+=1 if "TP" in hit else 0; paper["losses"]+=1 if "SL" in hit else 0; paper["open"]=None; save_json(PAPER_FILE,paper)
        send_msg(cid,f"📝 #{o.get('signal_id','G???')} XAU PAPER {paper['count']}/{PAPER_LIMIT} DONE {o['dir']} {hit} {r:+.2f}R\n{r_bar(r)}\nEntry {o['entry']:.2f} Price {price:.2f}\nRecord {paper['wins']}W/{paper['losses']}L",kb())
def bg_scan(cid):
    if not SCAN_LOCK.acquire(blocking=False):
        send_msg(cid,"⏳ Gold scan already dey run."); return
    try:
        send_msg(cid,"🥇 Scan started, dey check Gold session...")
        paper=get_paper(); price=get_price(); paxg=get_paxg_price()
        if paper["count"]>=PAPER_LIMIT: send_msg(cid,f"🏁 XAU Paper complete {paper['wins']}W/{paper['losses']}L",kb()); return
        if paper.get("open"): send_msg(cid,f"⏳ Paper open #{paper['open'].get('signal_id','G???')} {paper['open']['dir']} Entry {paper['open']['entry']:.2f} Now {price:.2f}" if price else "⏳ Paper open, price fail",kb()); return
        best,reason=analyze()
        if not best:
            send_msg(cid,f"😑 No Gold setup now.\nReason: {reason}\nSpot XAU price: {price:.2f}\nPAXG: {paxg:.2f} offset {price-paxg:+.2f}\nCompare Exness XAUUSD.\n🤖 Auto dey watch London/NY." if price and paxg else f"⚠️ No setup: {reason}\nPrice data fail.",kb()); return
        if not send_signal(cid,best): send_msg(cid,"⏳ Paper open or same signal don send.",kb())
    except Exception as e:
        print("SCAN",e); send_msg(cid,f"⚠️ Scan error {str(e)[:200]}")
    finally: SCAN_LOCK.release()
def auto_monitor():
    time.sleep(20); cycle=0
    while True:
        try:
            cid=get_chat(); cycle+=1
            if cid:
                check_paper(cid); paper=get_paper()
                if cycle%5==0 and not paper.get("open") and paper["count"]<PAPER_LIMIT:
                    ok,session=session_gate()
                    if ok and SCAN_LOCK.acquire(blocking=False):
                        try:
                            best,reason=analyze(); print("AUTO XAU",session,reason)
                            if best: send_signal(cid,best,auto=True)
                        finally: SCAN_LOCK.release()
        except Exception as e: print("AUTO",e)
        time.sleep(60)
async def start(u,c):
    save_chat(u.message.chat.id); p=get_paper(); ok,session=session_gate(); price=get_price(); paxg=get_paxg_price()
    await u.message.reply_text(f"🥇 SKELLY XAU V1.1 👑\n📝 Paper {p['count']}/{PAPER_LIMIT} {p['wins']}W/{p['losses']}L\n🕐 {session} {'✅' if ok else '⏳ wait'}\n💰 Spot XAU {price:.2f}\nPAXG {paxg:.2f} offset {price-paxg:+.2f}\n✅ 1H+15M agree, 5M sweep/BOS+FVG\nPress SCAN GOLD 🥇" if price and paxg else "🥇 SKELLY XAU V1.1\n⚠️ Price data fail, press SCAN make we test.",reply_markup=kb())
async def scan_cmd(u,c):
    save_chat(u.message.chat.id); threading.Thread(target=bg_scan,args=(u.message.chat.id,),daemon=True).start(); await u.message.reply_text("🥇 Scanning Gold...")
async def price_cmd(u,c):
    price=get_price(); paxg=get_paxg_price()
    await u.message.reply_text(f"💰 Spot XAU {price:.2f}\nPAXG {paxg:.2f} offset {price-paxg:+.2f}\nCompare Exness." if price and paxg else "⚠️ Price data fail.",reply_markup=kb())
async def monitor_cmd(u,c):
    p=get_paper(); o=p.get("open"); price=get_price()
    if o and price:
        r=r_value(o,price)
        await u.message.reply_text(f"📝 #{o.get('signal_id','G???')} XAU PAPER {o['dir']}\nLive {r:+.2f}R\n{r_bar(r)}\nEntry {o['entry']:.2f} Now {price:.2f} TP1 {o['tp1']:.2f} SL {o['sl']:.2f}",reply_markup=kb())
    else:
        ok,session=session_gate()
        await u.message.reply_text(f"🤖 Auto dey watch, no Gold paper open.\n🕐 {session}\n💰 Spot {price:.2f}" if price else "🤖 No paper open. Price fail.",reply_markup=kb())
async def daily_cmd(u,c):
    p=get_paper(); await u.message.reply_text(f"📝 XAU Paper {p['count']}/{PAPER_LIMIT} {p['wins']}W/{p['losses']}L",reply_markup=kb())
async def reset_cmd(u,c):
    save_json(PAPER_FILE,{"count":0,"wins":0,"losses":0,"open":None,"next_id":1})
    await u.message.reply_text(f"🔄 XAU RESET Paper 0/{PAPER_LIMIT}",reply_markup=kb())
async def btn_handler(u,c):
    q=u.callback_query; await q.answer(); save_chat(q.message.chat.id)
    if q.data=="SCAN": threading.Thread(target=bg_scan,args=(q.message.chat.id,),daemon=True).start(); await q.message.reply_text("🥇 Scanning Gold...")
    elif q.data=="MON": await monitor_cmd(q,c)
    elif q.data=="DAILY": await daily_cmd(q,c)
    elif q.data=="RESET": await reset_cmd(q,c)
def run_flask(): app.run(host="0.0.0.0",port=PORT)
def run_bot():
    asyncio.set_event_loop(asyncio.new_event_loop())
    a=ApplicationBuilder().token(BOT_TOKEN).post_init(setup_menu).build()
    for cmd,fn in [("start",start),("scan",scan_cmd),("monitor",monitor_cmd),("price",price_cmd),("daily",daily_cmd),("reset",reset_cmd)]: a.add_handler(CommandHandler(cmd,fn))
    a.add_handler(CallbackQueryHandler(btn_handler)); print("XAU V1.1 LIVE"); a.run_polling(drop_pending_updates=True)
if __name__=="__main__":
    threading.Thread(target=run_flask,daemon=True).start(); threading.Thread(target=auto_monitor,daemon=True).start(); run_bot()
