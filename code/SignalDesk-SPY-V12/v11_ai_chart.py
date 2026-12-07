"""Locally rendered chart from the exact numerical snapshot; no screen scraping."""
import base64
from io import BytesIO
from datetime import datetime
from v11_rules import ET

def render(packet):
    from PIL import Image,ImageDraw,ImageFont
    image=Image.new('RGB',(1200,1080),'#091310');d=ImageDraw.Draw(image)
    try:font=ImageFont.truetype('DejaVuSans.ttf',14)
    except OSError:font=ImageFont.load_default(size=14)
    d.text((18,9),('SYNTHETIC TEST | ' if packet.get('benchmark_only') else '')+'SPY | completed RTH candles through '+datetime.fromtimestamp(packet['context']['frames']['M1']['bars'][-1]['ts']+60,ET).isoformat(),font=font,fill='white')
    d.text((18,31),'Numbers are authoritative. Green up / red down. EMA9 cyan / EMA21 orange. Session VWAP gold.',font=font,fill='#bdd2c5')
    for index,label in enumerate(('M1','M5','M15')):
        frame=packet['context']['frames'][label];bars=frame['bars'][-70:];top=65+index*333
        d.text((18,top),label+' | '+str(len(bars))+' displayed bars | gaps: '+str(len(frame['gaps'])),font=font,fill='white')
        if not bars:continue
        lo=min(b['low'] for b in bars);hi=max(b['high'] for b in bars);span=max(.01,hi-lo)
        lo-=span*.08;hi+=span*.08
        y=lambda price:top+220-(price-lo)/(hi-lo)*185
        x=lambda i:72+i*1060/max(1,len(bars)-1)
        for j in range(5):
            price=lo+(hi-lo)*j/4;yy=y(price)
            d.line((68,yy,1150,yy),fill='#243b31');d.text((6,yy-7),f'{price:.2f}',font=font,fill='#9bbbaa')
        vol=max(1,max(b['volume'] for b in bars))
        for i,b in enumerate(bars):
            xx=x(i);color='#80e6aa' if b['close']>=b['open'] else '#ff8c91'
            d.line((xx,y(b['low']),xx,y(b['high'])),fill=color,width=1)
            a,z=sorted((y(b['open']),y(b['close'])));d.rectangle((xx-3,a,xx+3,max(z,a+1)),fill=color)
            d.rectangle((xx-3,top+265-b['volume']/vol*35,xx+3,top+265),fill=color)
        for field,color in (('ema9','#6bd4e0'),('ema21','#ffbd78'),('vwap','#f4d67d')):
            points=[(x(i),y(b[field])) for i,b in enumerate(bars) if b.get(field) is not None and lo<=b[field]<=hi]
            if len(points)>1:d.line(points,fill=color,width=2)
        for i in sorted(set((0,len(bars)//2,len(bars)-1))):
            d.text((max(70,x(i)-50),top+269),datetime.fromtimestamp(bars[i]['ts'],ET).strftime('%m-%d %H:%M'),font=font,fill='#bdd2c5')
        v=frame['indicators'];fmt=lambda key:'?' if v.get(key) is None else f'{v[key]:.2f}'
        d.text((18,top+292),'RSI14 '+fmt('rsi14')+'  MACD '+fmt('macd12_26')+' / '+fmt('macd_signal9')+
               '  ATR14 '+fmt('atr14')+'  ADX14 '+fmt('adx14')+'  DI+/- '+fmt('plus_di14')+'/'+fmt('minus_di14'),font=font,fill='#d8e9df')
    out=BytesIO();image.save(out,format='PNG');return out.getvalue()

def data_url(packet):return 'data:image/png;base64,'+base64.b64encode(render(packet)).decode('ascii')
