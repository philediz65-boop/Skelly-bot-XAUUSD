import os, threading, requests, time, json, asyncio, io, math
from flask import Flask
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler
from datetime import datetime, timezone, timedelta
from PIL import Image, ImageDraw, ImageFont

BOT_TOKEN=os.getenv("BOT_TOKEN","").strip(); PORT=int(os.getenv("PORT","10000"))
WAT=timezone(timedelta(hours=1)); PAPER_LIMIT=10
BALANCE=5.00; LOT=0.01; MAX_RISK=2.50
app=Flask(__name__); DATA_DIR="/data" if os.path.exists("/data") else "/tmp"
PAPER_FILE=f"{DATA_DIR}/xau_paper.json"; CHAT_FILE=f"{DATA_DIR}/xau_chat.json"; ALERT_FILE=f"{DATA_DIR}/xau_alert.json"
LOCK=threading.Lock(); SCAN_LOCK=threading.Lock(); CACHE={}; PRICE_CACHE={}; FONT_CACHE={}; EMOJI_CACHE={}
HEADERS={"User-Agent":"SKELLY-XAU-V2.1"}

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
def home(): return "SKELLY XAU V2.1 LIVE",200
@app.get("/health")
def health(): return "OK XAU V2.1",200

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
    if "spot" in PRICE_CACHE and time.time()-PRICE_CACHE["spot"][0]<30: return PRICE_CACHE["spot"][1]
    try:
        r=requests.get("https://api.gold-api.com/price/XAU",headers=HEADERS,timeout=6).json()
        price=float(r.get("price") or 0)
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
        d=c[i]-c[i-1]; g[i]=d if d>0 else 0; l[i]=-d if d>0 else 0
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
    checks_for=[f"1H {t1h} agrees",f"15M {t15} agrees",f"Session {session}"]; checks_against=[]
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
        sl_paxg=min(l[-11:-1])-atr*0.4; risk=max(1.5,min(3.0,paxg-sl_paxg)); sl=price-risk
        tp1,tp2,tp3=price+risk*1.2,price+risk*2,price+risk*3
    else:
        sl_paxg=max(h[-11:-1])+atr*0.4; risk=max(1.5,min(3.0,sl_paxg-paxg)); sl=price+risk
        tp1,tp2,tp3=price-risk*1.2,price-risk*2,price-risk*3
    setup=("Liquidity Sweep" if sweep else "BOS Breakout")+(" + FVG" if fvg else "")
    candles=[[k["o"]+offset,k["h"]+offset,k["l"]+offset,k["c"]+offset] for k in a5[-42:]]
    return {"dir":d,"entry":price,"sl":sl,"tp1":tp1,"tp2":tp2,"tp3":tp3,"risk":risk,"offset":offset,"rsi5":r5,"rsi15":r15,"adx":adx,"checklist":checklist,"checks_for":checks_for,"checks_against":checks_against,"trend15":t15,"trend1h":t1h,"session":session,"chart5":chart(a5),"chart15":chart(a15),"vol":vol[-1]/avg if avg else 1,"ema_dist":ema_dist,"candle_t":a5[-1]["t"],"setup":setup,"candles":candles},"OK"

def get_font(size,bold=True):
    key=(size,bold)
    if key in FONT_CACHE: return FONT_CACHE[key]
    name="DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"; path=f"/tmp/{name}"
    try:
        if not os.path.exists(path):
            r=requests.get(f"https://cdn.jsdelivr.net/npm/dejavu-fonts-ttf@2.37.3/ttf/{name}",timeout=10); r.raise_for_status()
            with open(path,"wb") as f: f.write(r.content)
        font=ImageFont.truetype(path,size)
    except:
        try: font=ImageFont.load_default(size=size)
        except: font=ImageFont.load_default()
    FONT_CACHE[key]=font; return font
def get_emoji(icon,size=44):
    key=(icon,size)
    if key in EMOJI_CACHE: return EMOJI_CACHE[key]
    code="-".join(f"{ord(ch):x}" for ch in icon if ord(ch)!=0xfe0f)
    try:
        r=requests.get(f"https://cdn.jsdelivr.net/gh/twitter/twemoji@14.0.2/assets/72x72/{code}.png",timeout=8); r.raise_for_status()
        im=Image.open(io.BytesIO(r.content)).convert("RGBA").resize((size,size))
    except: im=None
    EMOJI_CACHE[key]=im; return im
def draw_emoji_line(img,draw,x,y,line,size=40,color=(255,255,255),bold=True):
    parts=line.split(" ",1); icon=parts[0]; text=parts[1] if len(parts)>1 else ""
    em=get_emoji(icon,size+6)
    if em: img.paste(em,(x,y-3),em)
    else: draw.text((x,y),icon,font=get_font(size,bold),fill=color)
    draw.text((x+size+22,y),text,font=get_font(size,bold),fill=color)

def make_dashboard(best):
    W,H=1080,1680
    img=Image.new("RGB",(W,H),(5,10,24)); draw=ImageDraw.Draw(img,"RGBA")
    gold=(245,197,66); green=(38,214,124); red=(255,76,76)
    white=(255,255,255); muted=(165,185,215); panel=(10,24,52)
    buy=best["dir"]=="BUY"
    draw.rounded_rectangle((28,28,W-28,H-28),radius=34,fill=(7,17,38),outline=gold,width=3)
    draw_emoji_line(img,draw,62,52,f"🥇 XAUUSD {best['dir']} SETUP",50,gold,True)
    draw.text((65,122),f"#{best.get('signal_id','PREVIEW')}  •  SKELLY XAU V2.1  •  5M",font=get_font(29,False),fill=muted)
    x0,y0,x1,y1=58,178,W-58,900; chart_r=x1-118
    draw.rounded_rectangle((x0,y0,x1,y1),radius=22,fill=(4,10,24),outline=(48,72,112),width=2)
    candles=(best.get("candles") or [])[-38:]
    vals=[best["entry"],best["sl"],best["tp1"],best["tp2"]]
    for c in candles: vals += [c[1],c[2]]
    lo,hi=min(vals),max(vals); pad=max(1.2,(hi-lo)*0.10); lo-=pad; hi+=pad
    def Y(p): return y1-28-(p-lo)/(hi-lo)*(y1-y0-56)
    draw.rectangle((x0+2,min(Y(best["entry"]),Y(best["sl"])),chart_r,max(Y(best["entry"]),Y(best["sl"]))),fill=(255,60,60,42))
    draw.rectangle((x0+2,min(Y(best["entry"]),Y(best["tp2"])),chart_r,max(Y(best["entry"]),Y(best["tp2"]))),fill=(40,220,130,34))
    for i in range(7):
        yy=y0+32+i*(y1-y0-64)/6; price=hi-(yy-(y0+28))/(y1-y0-56)*(hi-lo)
        draw.line((x0+14,yy,chart_r,yy),fill=(27,44,74),width=1)
        draw.text((chart_r+12,yy-15),f"{price:.1f}",font=get_font(24,False),fill=muted)
    if candles:
        step=(chart_r-x0-55)/len(candles); bw=max(10,int(step*0.62)); closes=[]
        for i,c in enumerate(candles):
            cx=x0+30+i*step+step/2; col=green if c[3]>=c[0] else red; closes.append((cx,Y(c[3])))
            draw.line((cx,Y(c[1]),cx,Y(c[2])),fill=col,width=4)
            top,bottom=Y(max(c[0],c[3])),Y(min(c[0],c[3]))
            if bottom-top<5: bottom=top+5
            draw.rectangle((cx-bw/2,top,cx+bw/2,bottom),fill=col)
        if len(closes)>2: draw.line(closes,fill=(90,170,255,180),width=3)
    for label,price,col in [("SL",best["sl"],red),("ENTRY",best["entry"],gold),("TP1",best["tp1"],green),("TP2",best["tp2"],green)]:
        yy=Y(price)
        for xx in range(x0+14,chart_r-8,30): draw.line((xx,yy,xx+17,yy),fill=col,width=3)
        draw.rounded_rectangle((chart_r-132,yy-23,chart_r-8,yy+23),radius=9,fill=col)
        tw=draw.textlength(label,font=get_font(24,True)); draw.text((chart_r-70-tw/2,yy-16),label,font=get_font(24,True),fill=(4,10,24))
    zone_label="BUY ZONE" if buy else "SELL ZONE"; zy=(Y(best["entry"])+Y(best["sl"]))/2
    draw.rounded_rectangle((x0+24,zy-25,x0+225,zy+25),radius=12,fill=(255,76,76,210) if not buy else (38,214,124,210))
    draw.text((x0+43,zy-17),zone_label,font=get_font(27,True),fill=white)
    risk_money=best["risk"]*LOT*100; risk_pct=risk_money/BALANCE*100; bias_icon="📈" if buy else "📉"
    boxes=[f"{bias_icon} Bias: 1H {best['trend1h']} / 15M {best['trend15']}",f"🎯 Entry: {best['entry']:.2f}",f"🛑 Stop Loss: {best['sl']:.2f}",f"✅ TP1: {best['tp1']:.2f} (+1.2R)",f"🏆 TP2: {best['tp2']:.2f} (+2.0R)","⚖️ Risk : Reward 1 : 2.0",f"💰 Balance: ${BALANCE:.2f}",f"📦 Lot Size: {LOT:.2f}",f"⚠️ Risk: ${risk_money:.2f} ({risk_pct:.0f}%)",f"🔥 Checklist: {best.get('checklist',0):+d}"]
    yy=935
    for i in range(0,len(boxes),2):
        for j in range(2):
            xx=58+j*492; draw.rounded_rectangle((xx,yy,xx+472,yy+72),radius=16,fill=panel,outline=(42,66,105),width=2)
            col=red if boxes[i+j].startswith("⚠️") and risk_pct>=40 else white
            draw_emoji_line(img,draw,xx+22,yy+17,boxes[i+j],31,col,True)
        yy+=88
    layer2=best["entry"]+(best["sl"]-best["entry"])*0.45; layer3=best["entry"]+(best["sl"]-best["entry"])*0.75
    draw.rounded_rectangle((58,yy+4,W-58,yy+205),radius=18,fill=panel,outline=gold,width=2)
    draw_emoji_line(img,draw,82,yy+22,f"🧠 Setup: {best.get('setup','Clean Setup')}",34,gold,True)
    draw_emoji_line(img,draw,82,yy+78,f"🧱 Layers: {best['entry']:.2f}  •  {layer2:.2f}  •  {layer3:.2f}",32,white,True)
    draw_emoji_line(img,draw,82,yy+132,f"⏰ Session: {best.get('session','London')}",32,white,True)
    draw.text((62,H-72),"⚠ Use only ONE 0.01 entry. Compare Exness price first.",font=get_font(29,True),fill=gold)
    out=io.BytesIO(); img.save(out,"PNG"); out.seek(0); return out

def kb():
    p=get_paper()
    return InlineKeyboardMarkup([[InlineKeyboardButton('🥇 SCAN GOLD V2.1',callback_data="SCAN")],[InlineKeyboardButton('🖼️ DASHBOARD',callback_data="DASH"),InlineKeyboardButton('👀 MONITOR',callback_data="MON")],[InlineKeyboardButton(f'📝 {p["count"]}/{PAPER_LIMIT} {p["wins"]}W/{p["losses"]}L',callback_data="DAILY"),InlineKeyboardButton('🔄 RESET',callback_data="RESET")]])
async def setup_menu(a):
    try: await a.bot.set_my_commands([BotCommand("start","🥇 XAU V2.1"),BotCommand("scan","⚡ SCAN GOLD"),BotCommand("dashboard","🖼️ DASHBOARD"),BotCommand("monitor","👀 MONITOR"),BotCommand("price","💰 PRICE"),BotCommand("reset","🔄 RESET")])
    except: pass
def send_msg(cid,text,markup=None):
    try:
        p={"chat_id":cid,"text":text}
        if markup: p["reply_markup"]=markup.to_dict()
        requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",json=p,timeout=10,proxies={"http":None,"https":None})
    except Exception as e: print("SEND",e)
def send_photo(cid,photo,caption,markup=None):
    try:
        data={"chat_id":str(cid),"caption":caption}
        if markup: data["reply_markup"]=json.dumps(markup.to_dict())
        r=requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",data=data,files={"photo":("xau_dashboard.png",photo,"image/png")},timeout=20,proxies={"http":None,"https":None})
        print("PHOTO",r.status_code,r.text[:200]); return r.ok
    except Exception as e:
        print("PHOTO ERROR",e); return False
def r_value(o,price):
    risk=abs(o["entry"]-o["sl"])
    return ((price-o["entry"])/risk if o["dir"]=="BUY" else (o["entry"]-price)/risk) if risk else 0
def r_bar(r):
    pos=max(0,min(10,int((r+1)/2.2*10))); return "🔴"+"━"*pos+"●"+"━"*(10-pos)+"🟢"
def signal_caption(best,auto=False):
    risk_money=best["risk"]*LOT*100
    return (f"{'🤖 AUTO SIGNAL!' if auto else '🥇 NEW SIGNAL!'}\n🥇 #{best['signal_id']} XAUUSD {best['dir']}\n🎯 Entry: {best['entry']:.2f}\n🛑 Stop Loss: {best['sl']:.2f}\n✅ TP1: {best['tp1']:.2f}\n🏆 TP2: {best['tp2']:.2f}\n💰 Balance: ${BALANCE:.2f}\n📦 Lot Size: {LOT:.2f}\n⚠️ Risk: ${risk_money:.2f}\n🧠 Setup: {best.get('setup','Clean Setup')}\n🔥 Checklist: {best['checklist']:+d}\n⏰ Session: {best['session']}\n👀 Compare Exness price first boss.")
def send_signal(cid,best,auto=False):
    paper=get_paper()
    if paper.get("open") or paper["count"]>=PAPER_LIMIT: return False
    key=f"XAU_{best['dir']}_{best['candle_t']}"
    if load_json(ALERT_FILE,{}).get("key")==key: return False
    save_json(ALERT_FILE,{"key":key}); risk_money=best["risk"]*LOT*100
    if risk_money>MAX_RISK:
        send_msg(cid,f"⚠️ Setup blocked boss\n🥇 XAUUSD {best['dir']}\n📦 Lot: {LOT:.2f}\n⚠️ Risk: ${risk_money:.2f}\n💰 Balance: ${BALANCE:.2f}\n🛑 Stop too wide for $5 account.",kb()); return True
    best["signal_id"]=f"G{paper.get('next_id',1):03d}"; best["r_alerts"]=[]
    paper["next_id"]=paper.get("next_id",1)+1; paper["open"]=best; save_json(PAPER_FILE,paper)
    caption=signal_caption(best,auto)
    try:
        if not send_photo(cid,make_dashboard(best),caption,kb()): send_msg(cid,caption,kb())
    except Exception as e:
        print("DASHBOARD",e); send_msg(cid,caption,kb())
    return True
def check_paper(cid):
    paper=get_paper(); o=paper.get("open")
    if not o: return
    price=get_price()
    if not price: return
    r=r_value(o,price)
    for level in [0.5,1.0,1.5,2.0]:
        if r>=level and level not in o.get("r_alerts",[]):
            o.setdefault("r_alerts",[]).append(level); paper["open"]=o; save_json(PAPER_FILE,paper)
            send_msg(cid,f"📈 #{o.get('signal_id','G???')} XAUUSD {o['dir']} Live {r:+.2f}R\n{r_bar(r)}\n🎯 Entry {o['entry']:.2f}\n💰 Now {price:.2f}\n✅ TP1 {o['tp1']:.2f}\n🛑 SL {o['sl']:.2f}")
    hit=None
    if o["dir"]=="BUY" and price>=o["tp1"]: hit="TP1 ✅"
    if o["dir"]=="BUY" and price<=o["sl"]: hit="SL ❌"
    if o["dir"]=="SELL" and price<=o["tp1"]: hit="TP1 ✅"
    if o["dir"]=="SELL" and price>=o["sl"]: hit="SL ❌"
    if hit:
        paper["count"]+=1; paper["wins"]+=1 if "TP" in hit else 0; paper["losses"]+=1 if "SL" in hit else 0; paper["open"]=None; save_json(PAPER_FILE,paper)
        send_msg(cid,f"📝 #{o.get('signal_id','G???')} XAU PAPER {paper['count']}/{PAPER_LIMIT} DONE\n🥇 Direction: {o['dir']}\n🏁 Result: {hit} {r:+.2f}R\n{r_bar(r)}\n🎯 Entry {o['entry']:.2f}\n💰 Price {price:.2f}\n📊 Record {paper['wins']}W/{paper['losses']}L",kb())
def bg_scan(cid):
    if not SCAN_LOCK.acquire(blocking=False):
        send_msg(cid,"⏳ Gold scan already dey run."); return
    try:
        send_msg(cid,"🥇 Scan started, dey check Gold session...")
        paper=get_paper(); price=get_price(); paxg=get_paxg_price()
        if paper["count"]>=PAPER_LIMIT: send_msg(cid,f"🏁 XAU Paper complete {paper['wins']}W/{paper['losses']}L",kb()); return
        if paper.get("open"): send_msg(cid,f"⏳ Paper open #{paper['open'].get('signal_id','G???')} {paper['open']['dir']}\n🎯 Entry {paper['open']['entry']:.2f}\n💰 Now {price:.2f}" if price else "⏳ Paper open, price fail",kb()); return
        best,reason=analyze()
        if not best:
            send_msg(cid,f"😑 No Gold setup now.\n🧠 Reason: {reason}\n💰 Spot XAU: {price:.2f}\n🥇 PAXG: {paxg:.2f} offset {price-paxg:+.2f}\n👀 Compare Exness XAUUSD.\n🤖 Auto dey watch London/NY." if price and paxg else f"⚠️ No setup: {reason}\nPrice data fail.",kb()); return
        if not send_signal(cid,best): send_msg(cid,"⏳ Paper open or same signal don send.",kb())
    except Exception as e:
        print("SCAN",e); send_msg(cid,f"⚠️ Scan error {str(e)[:200]}")
    finally: SCAN_LOCK.release()
def send_preview(cid):
    price=get_price() or 3618.86; paxg=get_paxg_price() or price; offset=price-paxg; kl=get_klines("5m")
    if kl: candles=[[k["o"]+offset,k["h"]+offset,k["l"]+offset,k["c"]+offset] for k in kl[-42:]]
    else:
        candles=[]; p=price+7
        for i in range(42):
            o=p; c=o-0.22+math.sin(i/3)*0.55; candles.append([o,max(o,c)+0.35,min(o,c)-0.35,c]); p=c
    best={"signal_id":"PREVIEW","dir":"SELL","entry":price,"sl":price+2,"tp1":price-2.4,"tp2":price-4,"risk":2,"trend1h":"SELL","trend15":"SELL","setup":"OTE Retest + BOS","checks_for":[1,2,3,4],"checklist":4,"session":"London Preview","candles":candles}
    caption="🖼️ Dashboard Preview V2.1\n🥇 XAUUSD SELL\n💰 Balance: $5.00\n📦 Lot Size: 0.01\n⚠️ Preview only, no be signal."
    if not send_photo(cid,make_dashboard(best),caption,kb()): send_msg(cid,"⚠️ Dashboard image fail, check Render logs.",kb())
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
    await u.message.reply_text(f"🥇 SKELLY XAU V2.1 👑\n🖼️ Image dashboard ready\n💰 Balance: ${BALANCE:.2f}\n📦 Lot: {LOT:.2f}\n📝 Paper {p['count']}/{PAPER_LIMIT} {p['wins']}W/{p['losses']}L\n🕐 {session} {'✅' if ok else '⏳ wait'}\n💰 Spot XAU {price:.2f}\n🥇 PAXG {paxg:.2f} offset {price-paxg:+.2f}\nPress DASHBOARD make you preview am 🖼️" if price and paxg else "🥇 SKELLY XAU V2.1\n⚠️ Price data fail, press DASHBOARD make we test image.",reply_markup=kb())
async def scan_cmd(u,c):
    save_chat(u.message.chat.id); threading.Thread(target=bg_scan,args=(u.message.chat.id,),daemon=True).start(); await u.message.reply_text("🥇 Scanning Gold...")
async def dashboard_cmd(u,c):
    save_chat(u.message.chat.id); threading.Thread(target=send_preview,args=(u.message.chat.id,),daemon=True).start(); await u.message.reply_text("🖼️ Dey build dashboard image...")
async def price_cmd(u,c):
    price=get_price(); paxg=get_paxg_price()
    await u.message.reply_text(f"💰 Spot XAU {price:.2f}\n🥇 PAXG {paxg:.2f} offset {price-paxg:+.2f}\n👀 Compare Exness." if price and paxg else "⚠️ Price data fail.",reply_markup=kb())
async def monitor_cmd(u,c):
    p=get_paper(); o=p.get("open"); price=get_price()
    if o and price:
        r=r_value(o,price); await u.message.reply_text(f"📝 #{o.get('signal_id','G???')} XAU PAPER {o['dir']}\n📈 Live {r:+.2f}R\n{r_bar(r)}\n🎯 Entry {o['entry']:.2f}\n💰 Now {price:.2f}\n✅ TP1 {o['tp1']:.2f}\n🛑 SL {o['sl']:.2f}",reply_markup=kb())
    else:
        ok,session=session_gate(); await u.message.reply_text(f"🤖 Auto dey watch, no Gold paper open.\n🕐 {session}\n💰 Spot {price:.2f}" if price else "🤖 No paper open. Price fail.",reply_markup=kb())
async def daily_cmd(u,c):
    p=get_paper(); await u.message.reply_text(f"📝 XAU Paper {p['count']}/{PAPER_LIMIT} {p['wins']}W/{p['losses']}L",reply_markup=kb())
async def reset_cmd(u,c):
    save_json(PAPER_FILE,{"count":0,"wins":0,"losses":0,"open":None,"next_id":1}); await u.message.reply_text(f"🔄 XAU RESET Paper 0/{PAPER_LIMIT}",reply_markup=kb())
async def btn_handler(u,c):
    q=u.callback_query; await q.answer(); save_chat(q.message.chat.id)
    if q.data=="SCAN": threading.Thread(target=bg_scan,args=(q.message.chat.id,),daemon=True).start(); await q.message.reply_text("🥇 Scanning Gold...")
    elif q.data=="DASH": threading.Thread(target=send_preview,args=(q.message.chat.id,),daemon=True).start(); await q.message.reply_text("🖼️ Dey build dashboard image...")
    elif q.data=="MON": await monitor_cmd(q,c)
    elif q.data=="DAILY": await daily_cmd(q,c)
    elif q.data=="RESET": await reset_cmd(q,c)
def run_flask(): app.run(host="0.0.0.0",port=PORT)
def run_bot():
    asyncio.set_event_loop(asyncio.new_event_loop())
    a=ApplicationBuilder().token(BOT_TOKEN).post_init(setup_menu).build()
    for cmd,fn in [("start",start),("scan",scan_cmd),("dashboard",dashboard_cmd),("monitor",monitor_cmd),("price",price_cmd),("daily",daily_cmd),("reset",reset_cmd)]: a.add_handler(CommandHandler(cmd,fn))
    a.add_handler(CallbackQueryHandler(btn_handler)); print("XAU V2.1 LIVE"); a.run_polling(drop_pending_updates=True)
if __name__=="__main__":
    threading.Thread(target=run_flask,daemon=True).start(); threading.Thread(target=auto_monitor,daemon=True).start(); run_bot()
