"""Momentum: a private, multi-user Telegram daily coach (Python 3.10+)."""
import os
import json
import sqlite3
import logging
import asyncio
from datetime import datetime, date, time, timedelta, timezone
from zoneinfo import ZoneInfo
from getpass import getpass
from io import BytesIO

from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as K
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, filters

logging.basicConfig(level=logging.WARNING)
# Avoid logging URLs containing the bot token.
logging.getLogger('httpx').setLevel(logging.WARNING)
db = sqlite3.connect(os.path.expanduser('~/momentum.sqlite3'))
db.execute('CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, data TEXT NOT NULL)')
db.commit()

def load(uid):
    row = db.execute('SELECT data FROM users WHERE id=?', (uid,)).fetchone()
    return json.loads(row[0]) if row else None

def save(uid, u):
    db.execute('INSERT OR REPLACE INTO users VALUES (?,?)', (uid, json.dumps(u, ensure_ascii=False)))
    db.commit()

def clock(s):
    return datetime.strptime(s.strip(), '%H:%M').time()

def now(u):
    return datetime.now(ZoneInfo(u.get('tz', 'Europe/Rome')))

def window(u, day):
    z = ZoneInfo(u['tz'])
    a = datetime.combine(day, clock(u['start']), z)
    b = datetime.combine(day, clock(u['end']), z)
    if b <= a:
        b += timedelta(days=1)
    return a, b

def daykey(u):
    n = now(u)
    d = n.date()
    if clock(u['end']) <= clock(u['start']) and n.time() < clock(u['end']):
        d -= timedelta(days=1)
    return d.isoformat()

def record(u, key=None):
    key = key or daykey(u)
    return u.setdefault('logs', {}).setdefault(key, {})

def order(u):
    prev = (date.fromisoformat(daykey(u)) - timedelta(days=1)).isoformat()
    old = u.get('logs', {}).get(prev, {})
    return sorted(range(len(u['tasks'])), key=lambda i: (old.get(u['tasks'][i]['name'], 0)>0, old.get(u['tasks'][i]['name'], 0)>=u['tasks'][i]['min']))

def remaining(u):
    _, end = window(u, date.fromisoformat(daykey(u)))
    return max(0, int((end-now(u)).total_seconds()/60))

def keyboard(rows):
    return K([[B(label, callback_data=code) for label, code in row] for row in rows])

MENU = keyboard([[('📅 برنامه امروز','plan'),('✅ ثبت فعالیت','log')],[('⏱ تمرکز','focus'),('📊 گزارش امروز','report')],[('📈 گزارش هفتگی','week'),('📆 گزارش ماهانه','month')],[('🟩 تقویم عملکرد','heatmap'),('🔍 تحلیل و پیشنهاد','insights')],[('🏆 امتیاز و مدال','awards'),('📝 دفتر روزانه','journal')],[('⚡ انرژی و زمان آزاد','energy'),('🔔 یادآوری بعداً','snooze')],[('🎯 هدف هفتگی','goal'),('🛠 مدیریت فعالیت‌ها','manage')],[('🕐 ساعت یادآوری','reminders'),('🏖 تعطیلات','vacation')],[('📥 خروجی Excel','excel'),('⚙️ تنظیمات','settings')]])

def days_for(u, n, offset=0):
    d=date.fromisoformat(daykey(u))-timedelta(days=offset)
    return [(d-timedelta(days=i)).isoformat() for i in range(n-1,-1,-1)]

def minutes_for(u, days, name=None):
    logs=u.get('logs',{})
    return [logs.get(d,{}).get(name,0) if name is not None else sum(logs.get(d,{}).values()) for d in days]

def insights(u):
    days=days_for(u,7); prev=days_for(u,7,7)
    totals=sum(minutes_for(u,days)); previous=sum(minutes_for(u,prev))
    lines=[f'🔍 تحلیل ۷ روز اخیر: {totals} دقیقه در برابر {previous} دقیقه در ۷ روز قبل.']
    ranking=sorted(u['tasks'],key=lambda t:sum(v>0 for v in minutes_for(u,days,t['name'])))
    for t in ranking:
        vals=minutes_for(u,days,t['name']); active=sum(v>0 for v in vals); full=sum(v>=t['min'] for v in vals)
        lines.append(f'{t["name"]}: {active}/7 روز فعال، {full}/7 روز با هدف کامل')
    if not totals: lines.append('هنوز داده کافی برای تحلیل عادت‌ها وجود ندارد. امروز با پنج دقیقه از یکی از فعالیت‌ها شروع کن.')
    else:
        weak=ranking[0]['name']; lines.append(f'💡 پیشنهاد: فردا با ۵ تا ۱۵ دقیقه {weak} شروع کن؛ این فعالیت کمترین تعداد روز فعال را داشته است.')
    return '\n'.join(lines)

def awards(u):
    logs=u.get('logs',{}); active=sum(bool(sum(r.values())) for r in logs.values())
    total=sum(sum(r.values()) for r in logs.values()); points=sum(10 for r in logs.values() for v in r.values() if v>0)
    badges=[label for threshold,label in [(1,'🌱 شروع'),(7,'🏅 هفت روز فعال'),(30,'🏆 سی روز فعال')] if active>=threshold]
    return f'🏆 امتیاز: {points}\nسطح: {1+points//100}\nروزهای فعال: {active}\nکل زمان ثبت‌شده: {total} دقیقه\nمدال‌ها: '+('، '.join(badges) or 'هنوز مدالی نداری')+'\nهر فعالیت در هر روز ۱۰ امتیاز دارد.'

def reminder_slots(u,day):
    a,b=window(u,day); duration=b-a
    if u.get('custom_slots'):
        slots=[]
        for value in u['custom_slots']:
            slot=datetime.combine(day,clock(value),a.tzinfo)
            if slot<a: slot+=timedelta(days=1)
            if a<=slot<b: slots.append(slot)
        if slots: return sorted(set(slots))
    last=b-min(timedelta(minutes=30),duration/4)
    return [a+(last-a)*i/(u['reminders']-1) for i in range(u['reminders'])]

def report(u):
    r = record(u)
    tasks = u['tasks']
    done = sum(r.get(t['name'],0)>0 for t in tasks)
    achieved = sum(min(r.get(t['name'],0),t['min']) for t in tasks)
    total = sum(t['min'] for t in tasks)
    lines = [f"{'✅' if r.get(t['name'],0)>=t['min'] else '🟡' if r.get(t['name'],0)>0 else '⬜'} {t['name']}: {r.get(t['name'],0)}/{t['min']} دقیقه" for t in tasks]
    streak = 0
    d = date.fromisoformat(daykey(u))
    while all(u.get('logs',{}).get(d.isoformat(),{}).get(t['name'],0)>0 for t in tasks):
        streak += 1
        d -= timedelta(days=1)
    return '\n'.join(lines)+f'\n\nپیوستگی: {done/len(tasks):.0%}\nتحقق زمان هدف: {achieved/total:.0%}\n🔥 رکورد پیوسته فعلی: {streak} روز'

def plan(u):
    r = record(u)
    free = min(remaining(u),u.get('free',remaining(u))) if u.get('free_day')==daykey(u) else remaining(u)
    energy = u.get('energy','normal') if u.get('free_day')==daykey(u) else 'normal'
    cap = 15 if energy=='low' else 25 if energy=='normal' else 50
    pending = [(u['tasks'][i], max(0,u['tasks'][i]['min']-r.get(u['tasks'][i]['name'],0))) for i in order(u)]
    pending = [(t,m) for t,m in pending if m]
    lines = [f'⏳ تا پایان بازه: {remaining(u)//60} ساعت و {remaining(u)%60} دقیقه',f'زمان آزاد قابل برنامه‌ریزی: {free} دقیقه','پیشنهاد امروز (اولویت با کارهای عقب‌مانده دیروز):']
    if not pending: return '\n'.join(lines+['🎉 همه اهداف امروز تکمیل شده‌اند!'])
    left = free
    allocation = [0]*len(pending)
    # Give each unfinished activity a small start, then distribute remaining time.
    for i,(_,m) in enumerate(pending):
        v=min(m,5,left); allocation[i]+=v; left-=v
    for i,(_,m) in enumerate(pending):
        v=min(m-allocation[i],max(0,cap-allocation[i]),left); allocation[i]+=v; left-=v
    for i,(t,m) in enumerate(pending):
        lines.append(f"• {t['name']}: {allocation[i]} دقیقه اکنون (هدف باقی‌مانده {m} دقیقه)")
    lines.append('این یک پیشنهاد قابل تغییر است؛ اگر فقط چند دقیقه فرصت داری همان را ثبت کن.')
    return '\n'.join(lines)

PROMPTS = [ ('wake','معمولاً چه ساعتی بیدار می‌شوی؟ مثال: 11:00'), ('start','چه ساعتی فعالیت‌ها را شروع می‌کنی؟ مثال: 12:00'), ('end','چه ساعتی روز کاری تمام می‌شود؟ مثال: 00:00'), ('tz','در کدام شهر زندگی می‌کنی؟ فقط نام شهر، مثلاً میلان یا تهران.'), ('tasks','نام اولین فعالیت را بنویس (مثلاً Thesis).'), ('reminders','روزانه چند یادآوری؟ 3 یا 4'), ('goal','هدف هفتگی چند روز فعالیت؟ عدد 1 تا 7') ]

def city_timezone(city):
    aliases={'میلان':'Europe/Rome','milan':'Europe/Rome','milano':'Europe/Rome','تهران':'Asia/Tehran','tehran':'Asia/Tehran','رم':'Europe/Rome','rome':'Europe/Rome','roma':'Europe/Rome','لندن':'Europe/London','پاریس':'Europe/Paris','برلین':'Europe/Berlin','استانبول':'Europe/Istanbul','دبی':'Asia/Dubai'}
    key=city.strip().casefold()
    if key in aliases: return aliases[key]
    try:
        ZoneInfo(city); return city
    except KeyError: pass
    from geopy.geocoders import Nominatim
    from timezonefinder import TimezoneFinder
    places=Nominatim(user_agent='momentum-daily-coach',timeout=10).geocode(city,exactly_one=False,limit=5,addressdetails=True)
    if not places: raise ValueError('city not found')
    finder=TimezoneFinder()
    zones={finder.timezone_at(lat=p.latitude,lng=p.longitude) for p in places}
    zones.discard(None)
    if len(zones)!=1: raise ValueError('ambiguous city')
    return zones.pop()

async def start(update, context):
    if update.effective_chat.type != 'private': return
    uid=update.effective_user.id
    u=load(uid)
    if u and 'setup' in u:
        await update.message.reply_text(PROMPTS[u['setup']][1]); return
    if u and u.get('ready'):
        await update.message.reply_text('به Momentum خوش آمدی 🌱',reply_markup=MENU); return
    u={'setup':0,'logs':{},'sent':{},'ready':False}
    save(uid,u)
    await update.message.reply_text('سلام! با چند سؤال برنامه شخصی‌ات را می‌سازیم.\n'+PROMPTS[0][1])

async def message(update,context):
    if update.effective_chat.type!='private': return
    uid=update.effective_user.id; u=load(uid); s=update.message.text.strip()
    if not u:
        await update.message.reply_text('ابتدا /start را بزن.'); return
    if not u.get('ready') or 'setup' in u:
        i=u['setup']; field,_=PROMPTS[i]
        try:
            if field in ('wake','start','end'): value=clock(s).strftime('%H:%M')
            elif field=='tz':
                try: value=await asyncio.to_thread(city_timezone,s)
                except Exception:
                    await update.message.reply_text('شهر را پیدا نکردم یا چند شهر با این نام وجود دارند. نام شهر و کشور را بنویس، مثلاً Milan, Italy.'); return
                u['city']=s
                await update.message.reply_text(f'✅ منطقه زمانی: {value}')
            elif field=='tasks':
                draft=u.setdefault('draft_tasks',[])
                if 'draft_name' in u:
                    m=int(s)
                    if not 1<=m<=600: raise ValueError()
                    draft.append({'name':u.pop('draft_name'),'min':m})
                    save(uid,u)
                    await update.message.reply_text('فعالیت ثبت شد. نام فعالیت بعدی را بنویس یا برای پایان بنویس تمام.'); return
                if s.casefold() in ('تمام','done','پایان'):
                    if not draft: raise ValueError()
                    value=u.pop('draft_tasks')
                else:
                    if not 1<=len(s)<=45 or len(draft)>=12 or any(t['name']==s for t in draft): raise ValueError()
                    u['draft_name']=s; save(uid,u)
                    await update.message.reply_text(f'برای {s} حداقل چند دقیقه در روز؟ فقط عدد بنویس.'); return
            else:
                value=int(s)
                if field=='reminders' and value not in (3,4) or field=='goal' and not 1<=value<=7: raise ValueError()
        except (ValueError,KeyError):
            await update.message.reply_text('ورودی معتبر نیست. دوباره امتحان کن.\n'+PROMPTS[i][1]); return
        u[field]=value
        if i+1<len(PROMPTS):
            u['setup']=i+1; save(uid,u); await update.message.reply_text(PROMPTS[i+1][1])
        else:
            u.pop('setup'); u['ready']=True; save(uid,u); await update.message.reply_text('برنامه آماده است! 🌱',reply_markup=MENU)
        return
    pending=u.pop('pending',None)
    if not pending:
        await update.message.reply_text('از منو انتخاب کن.',reply_markup=MENU); return
    try:
        kind=pending[0]
        if kind=='journal':
            if not 1<=len(s)<=1000: raise ValueError()
            u.setdefault('journal',{})[daykey(u)]={'note':s,'energy':u.get('energy','normal')}; reply='✅ یادداشت امروز ذخیره شد.'
        elif kind=='add_name':
            if not 1<=len(s)<=45 or len(u['tasks'])>=12 or any(t['name']==s for t in u['tasks']): raise ValueError()
            u['pending']=['add_min',s]; save(uid,u); await update.message.reply_text('حداقل چند دقیقه؟ فقط عدد بنویس.'); return
        elif kind=='add_min':
            m=int(s)
            if not 1<=m<=600: raise ValueError()
            u['tasks'].append({'name':pending[1],'min':m}); reply='✅ فعالیت اضافه شد.'
        elif kind=='edit_min':
            m=int(s)
            if not 1<=m<=600: raise ValueError()
            t=next((t for t in u['tasks'] if t['name']==pending[1]),None)
            if t is None: raise ValueError()
            t['min']=m; reply='✅ هدف زمانی تغییر کرد.'
        elif kind=='rename_task':
            old=pending[1]
            if not 1<=len(s)<=45 or any(t['name']==s for t in u['tasks']) or any(s in r for r in u.get('logs',{}).values()): raise ValueError()
            t=next((t for t in u['tasks'] if t['name']==old),None)
            if t is None: raise ValueError()
            t['name']=s
            for r in u.get('logs',{}).values():
                if old in r: r[s]=r.pop(old)
            for field in ('timer','finished_focus'):
                if u.get(field,{}).get('name')==old: u[field]['name']=s
            reply='✅ نام فعالیت و سابقه آن به‌روزرسانی شد.'
        elif kind=='weekly_goal':
            m=int(s)
            if not 1<=m<=7: raise ValueError()
            u['goal']=m; reply='✅ هدف هفتگی تغییر کرد.'
        elif kind=='custom_slots':
            values=[clock(v).strftime('%H:%M') for v in s.replace('،',',').split(',')]
            if not 1<=len(values)<=6 or len(set(values))!=len(values): raise ValueError()
            a,b=window(u,date.fromisoformat(daykey(u)))
            for value in values:
                slot=datetime.combine(a.date(),clock(value),a.tzinfo)
                if slot<a: slot+=timedelta(days=1)
                if not a<=slot<b: raise ValueError()
            u['custom_slots']=values; reply='✅ ساعت‌های یادآوری ذخیره شد.'
        elif kind=='log' and 1<=int(s)<=1440:
            m=int(s)
            name=pending[1]; r=record(u); r[name]=r.get(name,0)+m
            reply='✅ زمان ثبت شد.\n'+report(u)
        elif kind=='free' and 0<=int(s)<=1440:
            m=int(s)
            u['free']=m; u['free_day']=daykey(u); reply=plan(u)
        else: raise ValueError()
    except ValueError:
        u['pending']=pending; reply='ورودی معتبر نیست. لطفاً مطابق سؤال دوباره وارد کن.'
    save(uid,u); await update.message.reply_text(reply,reply_markup=MENU)

def task_buttons(u,prefix):
    return keyboard([[(t['name'],f'{prefix}:{i}')] for i,t in enumerate(u['tasks'])]+[[('بازگشت','menu')]])

async def callback(update,context):
    q=update.callback_query; await q.answer()
    if update.effective_chat.type!='private': return
    uid=q.from_user.id; u=load(uid); action=q.data
    if not u or not u.get('ready') or 'setup' in u: return
    reply=''; kb=MENU
    if action=='menu': u.pop('pending',None); reply='منوی اصلی'
    elif action=='plan': reply=plan(u)
    elif action=='report': reply=report(u)
    elif action=='log': reply='کدام فعالیت؟'; kb=task_buttons(u,'log')
    elif action.startswith('log:'):
        i=int(action.split(':')[1]); u['pending']=['log',u['tasks'][i]['name']]; reply='چند دقیقه روی این فعالیت کار کردی؟ عدد وارد کن.'; kb=None
    elif action=='focus': reply='روی کدام فعالیت تمرکز می‌کنی؟'; kb=task_buttons(u,'focus')
    elif action.startswith('focus:'):
        i=int(action.split(':')[1]); reply='مدت تمرکز را انتخاب کن.'; kb=keyboard([[('25 دقیقه',f'timer:{i}:25'),('50 دقیقه',f'timer:{i}:50')],[('بازگشت','menu')]])
    elif action.startswith('timer:'):
        _,i,m=action.split(':'); m=int(m)
        u['timer']={'name':u['tasks'][int(i)]['name'],'min':m,'due':datetime.now(timezone.utc).timestamp()+60*m}; reply=f'⏱ تایمر {m} دقیقه شروع شد.'; kb=keyboard([[('لغو تایمر','cancel_timer')]])
    elif action=='cancel_timer': u.pop('timer',None); reply='تایمر لغو شد.'
    elif action=='confirm_focus':
        f=u.pop('finished_focus',None)
        if f:
            r=record(u,f['day']); r[f['name']]=r.get(f['name'],0)+f['min']; reply='✅ زمان تمرکز ثبت شد.'
        else: reply='جلسه‌ای برای ثبت وجود ندارد.'
    elif action=='discard_focus': u.pop('finished_focus',None); reply='جلسه ثبت نشد.'
    elif action=='energy': reply='الان کجایی؟'; kb=keyboard([[('🏠 خانه','place:خانه'),('💼 کار','place:کار')],[('🎓 دانشگاه','place:دانشگاه'),('🚇 بیرون','place:بیرون')]])
    elif action.startswith('place:'):
        u['place']=action.split(':',1)[1]; reply='انرژی‌ات چطور است؟'; kb=keyboard([[('کم','e:low'),('متوسط','e:normal'),('زیاد','e:high')]])
    elif action.startswith('e:'): u['energy']=action.split(':')[1]; u['pending']=['free']; reply='الان چند دقیقه وقت آزاد داری؟'; kb=None
    elif action=='snooze': u['snooze']=datetime.now(timezone.utc).timestamp()+3600; reply='⏰ یک ساعت دیگر یادآوری می‌کنم.'
    elif action=='vacation': u['paused']=not u.get('paused',False); reply='یادآوری‌ها متوقف شدند.' if u['paused'] else 'یادآوری‌ها دوباره فعال شدند.'
    elif action=='settings':
        u['setup']=0; u.pop('draft_tasks',None); u.pop('draft_name',None); u.pop('custom_slots',None); reply='تنظیمات جدید (سوابق قبلی حفظ می‌شوند).\n'+PROMPTS[0][1]; kb=None
    elif action=='goal': u['pending']=['weekly_goal']; reply=f'هدف فعلی: {u["goal"]} روز. هدف جدید را بین 1 تا 7 وارد کن.'; kb=None
    elif action=='insights': reply=insights(u)
    elif action=='awards': reply=awards(u)
    elif action=='journal':
        u['pending']=['journal']; reply='امروز چه احساسی داشتی؟ چه چیزی خوب پیش رفت؟ چه چیزی را فردا تغییر می‌دهی؟ (حداکثر ۱۰۰۰ حرف)'; kb=None
        old=u.get('journal',{}).get(daykey(u))
        if old: reply+='\nیادداشت قبلی امروز: '+old['note']+'\nمتن جدید جایگزین آن می‌شود.'
    elif action=='manage': reply='مدیریت فعالیت‌ها'; kb=keyboard([[('➕ افزودن','add_task'),('✏️ تغییر زمان','edit_task')],[('تغییر نام','rename_menu'),('🗃 حذف از برنامه','remove_task')],[('بازگشت','menu')]])
    elif action=='add_task': u['pending']=['add_name']; reply='نام فعالیت جدید؟'; kb=None
    elif action=='edit_task': reply='کدام فعالیت؟'; kb=task_buttons(u,'editmin')
    elif action=='rename_menu': reply='نام کدام فعالیت تغییر کند؟'; kb=task_buttons(u,'rename')
    elif action=='remove_task': reply='کدام فعالیت از برنامه حذف شود؟ سوابق آن باقی می‌ماند.'; kb=task_buttons(u,'remove')
    elif action.startswith(('editmin:','remove:','rename:')):
        i=int(action.split(':')[1])
        if not 0<=i<len(u['tasks']): return
        if action.startswith('rename:'):
            u['pending']=['rename_task',u['tasks'][i]['name']]; reply='نام جدید فعالیت؟'; kb=None
        elif action.startswith('editmin:'):
            u['pending']=['edit_min',u['tasks'][i]['name']]; reply='هدف جدید چند دقیقه باشد؟'; kb=None
        elif len(u['tasks'])>1:
            reply='فعالیت از برنامه حذف شد: '+u['tasks'].pop(i)['name']
        else: reply='حداقل یک فعالیت باید باقی بماند.'
    elif action=='reminders': reply='ساعت‌های یادآوری خودت را مشخص کن یا به حالت خودکار برگرد.'; kb=keyboard([[('تنظیم ساعت','custom_slots'),('خودکار','auto_slots')],[('بازگشت','menu')]])
    elif action=='custom_slots': u['pending']=['custom_slots']; reply='ساعت‌ها را با کاما جدا کن؛ مثلاً 12:00,16:00,20:00,23:30. همه باید در بازه فعالیتت باشند.'; kb=None
    elif action=='auto_slots': u.pop('custom_slots',None); reply='یادآوری خودکار فعال شد.'
    elif action=='month': await extended_report(context.bot,uid,u,30); return
    elif action=='heatmap': await heatmap(context.bot,uid,u); return
    elif action=='week':
        save(uid,u); await weekly(context.bot,uid,u); await context.bot.send_message(uid,insights(u)); return
    elif action=='excel':
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        wb=Workbook(); ws=wb.active; ws.title='Activity Log'
        ws.append(['Date','Activity','Minutes'])
        for day, entries in sorted(u.get('logs',{}).items()):
            for name, minutes in entries.items():
                ws.append([day,name,minutes]); ws.cell(ws.max_row,2).data_type='s'
        for cell in ws[1]:
            cell.font=Font(bold=True,color='FFFFFF'); cell.fill=PatternFill('solid',fgColor='176B68')
        for col,width in [('A',16),('B',35),('C',15)]: ws.column_dimensions[col].width=width
        ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
        journal=wb.create_sheet('Daily Journal'); journal.append(['Date','Energy','Note'])
        for day, entry in sorted(u.get('journal',{}).items()):
            journal.append([day,entry['energy'],entry['note']]); journal.cell(journal.max_row,3).data_type='s'
        journal.column_dimensions['A'].width=16; journal.column_dimensions['B'].width=16; journal.column_dimensions['C'].width=70
        b=BytesIO(); wb.save(b); b.seek(0)
        await q.message.reply_document(b,filename='momentum_progress.xlsx'); return
    else: return
    save(uid,u); await q.message.reply_text(reply,reply_markup=kb)

async def weekly(bot,uid,u):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    d=date.fromisoformat(daykey(u)); days=[(d-timedelta(days=i)).isoformat() for i in range(6,-1,-1)]
    fig,ax=plt.subplots(figsize=(9,4)); lines=['📊 هفت روز اخیر']
    for t in u['tasks']:
        name=t['name']; vals=[u.get('logs',{}).get(k,{}).get(name,0) for k in days]
        ax.plot([k[5:] for k in days],vals,marker='o',label=name)
        active=sum(v>0 for v in vals); lines.append(f'{name}: {active}/7 روز، {sum(vals)} دقیقه | هدف {u["goal"]} روز')
    ax.set_ylabel('Minutes'); ax.set_title('Weekly progress'); ax.grid(alpha=.2); ax.legend(fontsize=8); fig.tight_layout()
    b=BytesIO(); fig.savefig(b,format='png',dpi=150); plt.close(fig); b.seek(0)
    await bot.send_message(uid,'\n'.join(lines),reply_markup=MENU)
    await bot.send_photo(uid,b)

async def extended_report(bot,uid,u,n):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    days=days_for(u,n); prev=days_for(u,n,n)
    values=minutes_for(u,days); previous=minutes_for(u,prev)
    fig,ax=plt.subplots(figsize=(11,4)); ax.bar(range(n),values,color='#25877D')
    ticks=list(range(0,n,5)); ax.set_xticks(ticks,[days[i][5:] for i in ticks]); ax.set_ylabel('Minutes'); ax.set_title('Last 30 days • Daily activity'); ax.grid(axis='y',alpha=.2); ax.set_axisbelow(True)
    fig.tight_layout(); b=BytesIO(); fig.savefig(b,format='png',dpi=180); plt.close(fig); b.seek(0)
    lines=[f'📆 گزارش ۳۰ روز اخیر\nکل زمان: {sum(values)} دقیقه\n۳۰ روز قبل: {sum(previous)} دقیقه\nتغییر: {sum(values)-sum(previous):+d} دقیقه\nروزهای فعال: {sum(v>0 for v in values)}/{n}']
    for t in u['tasks']:
        vals=minutes_for(u,days,t['name']); lines.append(f'{t["name"]}: {sum(vals)} دقیقه | {sum(v>0 for v in vals)}/{n} روز فعال')
    await bot.send_message(uid,'\n'.join(lines),reply_markup=MENU); await bot.send_photo(uid,b)

async def heatmap(bot,uid,u):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    d=date.fromisoformat(daykey(u)); start=d-timedelta(days=d.weekday()+11*7)
    matrix=np.full((7,12),np.nan)
    for i in range(84):
        day=start+timedelta(days=i)
        if day<=d: matrix[day.weekday(),i//7]=sum(v>0 for v in u.get('logs',{}).get(day.isoformat(),{}).values())
    fig,ax=plt.subplots(figsize=(10,4)); cmap=plt.get_cmap('Greens').copy(); cmap.set_bad('#eeeeee')
    im=ax.imshow(matrix,cmap=cmap,vmin=0,vmax=max(1,int(np.nanmax(matrix))),aspect='equal'); ax.set_yticks(range(7),['Mon','Tue','Wed','Thu','Fri','Sat','Sun']); ax.set_xticks(range(12),[(start+timedelta(weeks=i)).strftime('%m/%d') for i in range(12)],rotation=45,ha='right'); ax.set_title('Habit calendar • Activities per day'); fig.colorbar(im,ax=ax,label='Activities'); fig.tight_layout()
    b=BytesIO(); fig.savefig(b,format='png',dpi=180); plt.close(fig); b.seek(0)
    await bot.send_photo(uid,b,caption='🟩 تقویم ۱۲ هفته‌ای: رنگ تیره‌تر یعنی فعالیت‌های ثبت‌شده بیشتر.',reply_markup=MENU)

async def tick(context):
    for uid,raw in db.execute('SELECT id,data FROM users').fetchall():
        u=json.loads(raw)
        if not u.get('ready') or 'setup' in u: continue
        try:
            ts=datetime.now(timezone.utc).timestamp(); n=now(u); key=daykey(u)
            if u.get('timer') and ts>=u['timer']['due']:
                f=u.pop('timer'); f['day']=key; u['finished_focus']=f
                save(uid,u)
                await context.bot.send_message(uid,f'⏱ پایان تمرکز: {f["name"]}. انجام شد؟',reply_markup=keyboard([[('✅ ثبت زمان','confirm_focus'),('ثبت نکن','discard_focus')]]))
            if u.get('paused'): continue
            if u.get('snooze') and ts>=u['snooze']:
                u.pop('snooze'); save(uid,u); await context.bot.send_message(uid,'⏰ وقت بررسی برنامه است.\n'+plan(u),reply_markup=MENU)
            slots=reminder_slots(u,date.fromisoformat(key))
            for i,slot in enumerate(slots):
                tag=f'{key}:{slot.strftime("%H:%M")}'
                if slot<=n<slot+timedelta(minutes=3) and tag not in u['sent']:
                    u['sent'][tag]=True; u['sent']={k:v for k,v in u['sent'].items() if k.startswith(key)}; save(uid,u)
                    final=i==len(slots)-1
                    body='🌙 گزارش پایان روز\n'+report(u) if final else '🌱 بررسی برنامه\n'+plan(u)+'\n\nبا دکمه انرژی و زمان آزاد شرایطت را مشخص کن.'
                    await context.bot.send_message(uid,body,reply_markup=MENU)
                    if final and date.fromisoformat(key).weekday()==6: await weekly(context.bot,uid,u)
                    if final and (date.fromisoformat(key)+timedelta(days=1)).day==1: await extended_report(context.bot,uid,u,30)
        except Exception as exc:
            logging.warning('Reminder failed for user %s: %s',uid,type(exc).__name__)

def build_app():
    token=(os.getenv('TELEGRAM_BOT_TOKEN') or getpass('Bot token: ')).strip()
    app=Application.builder().token(token).build()
    app.add_handler(CommandHandler('start',start))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,message))
    app.job_queue.run_repeating(tick,interval=30,first=1)
    return app

async def start_notebook():
    app=build_app()
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    print('Momentum V3 is running. Open your bot and send /start.')
    return app

def main():
    app=build_app()
    print('Momentum V3 is running. Open your bot and send /start.')
    app.run_polling(close_loop=False)

if __name__=='__main__':
    main()
