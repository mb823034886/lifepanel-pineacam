"""Render LifePanel for the MaixCAM2 touchscreen."""

import argparse
from functools import lru_cache
from pathlib import Path
import signal
from sqlite3 import Error as SQLiteError
from subprocess import SubprocessError
from time import monotonic, time

from PIL import Image, ImageDraw, ImageFont

from desktop import FAMILY_NAMES, PANEL_READY, demo_group, read_desktop, request_desktop, start_family_group
from explore import HERE, MODE_EXIT, MODE_LABEL, imported_context, load_config, load_data, state_update
from guide_audio import GuideAudio, clip_duration
from guide_motion import DURATION as GUIDE_DURATION, guide_frame
from life_memory import LifeMemory
from installation import LANGUAGE_SETUP, finish_guide, guide_due
from language import LANGUAGES, load_preferences, save_preference, translate, translate_demo
from personal_status import load_identity, load_status, save_status
from profile_transfer import ProfileTransfer, qr_image
from recent_context import RecentContext
from wake_words import load_wake_words
from visuals import AMBER, BG, BLUE, FONT, HEIGHT, INK, LINE, MUTED, PAPER, SPLASH_DURATION, TINT, WIDTH
from visuals import PET_STATES, backdrop, caption_bubble, glass, paint_pet, pet_badge, splash, stage

SCROLL_AREAS = {'dashboard':(145,420), 'profile':(145,420), 'home':(145,420)}
PET_POSITIONS = {'tutorial':(264,114),'settings':(578,123),'wake_settings':(579,122),'upload':(576,105)}
SWIPE_THRESHOLD = 8
STATUS_PRESETS = ('精力不错','有点累','心情不错','想早点休息')


class Panel:
    def __init__(self, dashboard, imported, font, note="", memory=None, first_run=False, choose_language=False):
        self.dashboard_data = dashboard
        self.preferences = load_preferences()
        self.data = translate_demo(dashboard, self.interface_language)
        self.settings_return = 'dashboard'
        self.wake_settings_return = 'settings'
        self.settings_note = ''
        self.imported = imported
        self.font_path = font
        self.page = ('language_setup' if choose_language else 'explore' if note
                     else 'tutorial' if first_run else 'dashboard')
        self.language_setup_error = False
        self.memory = memory
        self.recent_context = RecentContext() if memory is not None else None
        self.history_page = self.tour_page = 0
        self.guide_started_at = None
        self.guide_animation_duration = GUIDE_DURATION
        self.guide_scene = None
        self.guide_sound = True
        self.guide_interrupted = False
        self.tour_return = 'dashboard'
        self.tour_first_run = first_run
        self.range = "day"
        self.metric = "heart"
        self.event_page = 0
        self.family_view = 'chat'
        self.family_count = 0
        self.family_chat_height = 0
        self.transfer = ProfileTransfer()
        self.upload_kind = 'identity'
        self.upload_return = 'dashboard'
        self.upload_note = ''
        self.qr = None
        self.pet_greeted = None
        self.addon_index = 0
        self.note = note
        self.status_note = ''
        self.action = None
        self.controls = []
        self.scroll_offsets = dict.fromkeys(SCROLL_AREAS,0)
        self.scroll_limit = 0
        self.document_targets = {}
        self.pointer = None
        self.pointer_down = False
        self.swiping = False
        self.desktop_pet_positions = {}
        self.desktop_pet_hit = None
        self.desktop_pet_drag = None
        self.dismissed_caption = ''
        self.desktop_greeted = None
        self.scroll_gesture_at = 0

    @property
    def interface_language(self):
        return self.preferences['interface']

    def t(self, label):
        return translate(label, self.interface_language)

    def apply_preferences(self, preferences):
        previous=self.interface_language
        changed=preferences!=self.preferences
        self.preferences=preferences
        if previous!=self.interface_language:
            self.data=translate_demo(self.dashboard_data,self.interface_language)
            self.guide_started_at=None
            if self.page=='upload' and self.qr:
                with self.transfer.lock:
                    if self.transfer.code:
                        link=self.transfer.link(self.upload_kind,self.interface_language)
                        self.qr=qr_image(link+'#'+self.transfer.code)
        return changed

    def desktop_pet_center(self):
        return self.desktop_pet_positions.get(self.page,PET_POSITIONS.get(self.page,(580,121)))

    @lru_cache(maxsize=20)
    def font(self, size):
        return ImageFont.truetype(self.font_path, size)

    def rect(self, box, fill=PAPER, radius=12, outline=None):
        glass(self.draw,box,fill,radius,outline)

    def text(self, x, y, value, size=20, fill=INK, anchor="lt"):
        self.draw.text((x, y), value, font=self.font(size), fill=fill, anchor=anchor)

    @lru_cache(maxsize=32)
    def wrap(self, value, max_width, size):
        font = self.font(size)
        estimate = max(1,int(max_width/max(1,font.getlength('田'))))
        lines = []
        for paragraph in value.splitlines():
            if not paragraph:
                lines.append('')
                continue
            start = 0
            while start < len(paragraph):
                remaining = len(paragraph)-start
                low,high = 0,min(estimate,remaining)
                step = 1
                while font.getlength(paragraph[start:start+high]) <= max_width:
                    low = high
                    if high == remaining:
                        break
                    high = min(remaining,high+step)
                    step *= 2
                while high-low > 1:
                    middle = (low+high)//2
                    if font.getlength(paragraph[start:start+middle]) <= max_width:
                        low = middle
                    else:
                        high = middle
                count = max(1,low)
                if count < remaining and not paragraph[start+count].isspace():
                    segment = paragraph[start:start+count]
                    word_break = segment.rfind(' ')
                    if word_break > 0 and all(ord(char) < 256 or char in '’“”' for char in segment):
                        count = word_break
                lines.append(paragraph[start:start+count].rstrip())
                start += count
                while start < len(paragraph) and paragraph[start].isspace():
                    start += 1
                if start < len(paragraph):
                    estimate = count
        return lines

    def block(self, x, y, value, width, size=20, lines=2, fill=INK):
        wrapped = self.wrap(value, width, size)
        for i, line in enumerate(wrapped[:lines]):
            if i == lines - 1 and len(wrapped) > lines:
                line = line[:-1] + "…"
            self.text(x, y + i * (size + 7), line, size, fill)

    def button(self, box, label, action, active=False, size=20):
        self.rect(box, BLUE if active else TINT, 10)
        x0, y0, x1, y1 = box
        self.text((x0+x1)//2, (y0+y1)//2, label, size, PAPER if active else BLUE, "mm")
        self.controls.append((box, action))

    def heading(self, title, subtitle):
        self.rect((16, 12, 624, 89), PAPER, 17)
        self.draw.line((33,15,121,15),fill=(255,255,255,246),width=2)
        self.text(33, 22, title, 30)
        self.text(34, 62, subtitle, 17, MUTED)

    def back_button(self, target):
        self.button((501,29,606,70),self.t('返回上一级'),('page',target),size=16)

    def scroll_to(self, position):
        offset = max(0,min(self.scroll_limit,round(position)))
        changed = offset != self.scroll_offsets[self.page]
        self.scroll_offsets[self.page] = offset
        return changed

    def scroll_view(self, content_height, render):
        top,bottom = SCROLL_AREAS[self.page]
        view_height = bottom-top
        self.scroll_limit = max(0,content_height-view_height)
        self.scroll_to(self.scroll_offsets[self.page])
        offset = self.scroll_offsets[self.page]
        view = self.frame.crop((0,top,WIDTH,bottom))
        outer_draw = self.draw
        first_control = len(self.controls)
        self.draw = ImageDraw.Draw(view,'RGBA')
        try:
            render(-offset,view)
        finally:
            self.draw = outer_draw
        motion=max(0.0,1.0-(monotonic()-self.scroll_gesture_at)/.22)
        zoom=1.0+.042*motion
        if motion:
            half_width=WIDTH/(2*zoom)
            half_height=view_height/(2*zoom)
            view=view.resize(view.size,Image.Resampling.BILINEAR,
                             box=(WIDTH/2-half_width,view_height/2-half_height,
                                  WIDTH/2+half_width,view_height/2+half_height))
        self.frame.paste(view,(0,top))
        clipped = []
        for (x0,y0,x1,y1),action in self.controls[first_control:]:
            first=max(top,round(top+view_height/2+(y0-view_height/2)*zoom))
            last=min(bottom-1,round(top+view_height/2+(y1-view_height/2)*zoom))
            if first <= last:
                left=round(WIDTH/2+(x0-WIDTH/2)*zoom)
                right=round(WIDTH/2+(x1-WIDTH/2)*zoom)
                clipped.append(((left,first,right,last),action))
        self.controls[first_control:] = clipped
        if self.scroll_limit:
            thumb = max(27,round(view_height*view_height/content_height))
            thumb_top = top+round((view_height-thumb)*offset/self.scroll_limit)
            self.rect((628,top,633,bottom-1),TINT,3)
            self.rect((628,thumb_top,633,thumb_top+thumb-1),'#688cac',3)

    def reading_layout(self, sections, start=0):
        cards = []
        top = start
        for title,value in sections:
            lines = self.wrap(value,565,18)
            bottom = top+54+len(lines)*27
            cards.append((top,bottom,title,lines))
            top = bottom+10
        return cards,top

    @lru_cache(maxsize=64)
    def reading_line(self, value):
        mask = Image.new('L',(570,27))
        ImageDraw.Draw(mask).text((0,0),value,255,self.font(18),anchor='lt')
        return mask

    def reading_cards(self, cards, shift, view):
        view_height = view.height
        for top,bottom,title,lines in cards:
            y = top+shift
            if bottom+shift<0 or y>=view_height:
                continue
            self.rect((18,y,619,bottom+shift),PAPER,12,LINE)
            if y+12 > -20:
                self.text(33,y+12,title,17,BLUE)
            text_y = y+39
            first = max(0,(-text_y)//27)
            last = min(len(lines),(view_height-text_y+26)//27)
            for index in range(first,last):
                view.paste(INK,(33,text_y+index*27),self.reading_line(lines[index]))

    def nav(self):
        self.rect((16, 423, 624, 468), PAPER, 15)
        current = {"profile": "dashboard", "health": "dashboard", "timeline": "dashboard", "history": "dashboard", "recent": "dashboard", "upload": "dashboard", "status_page": "dashboard", "addon": "shop"}.get(self.page, self.page)
        for i, (key, label) in enumerate((("dashboard", self.t("我的档案")), ("home", self.t("家庭")), ("explore", self.t("实时探索")), ("shop", self.t("百宝商城")))):
            self.button((22+i*122,428,139+i*122,463),label,("page",key),key == current,18)
        self.button((510,428,617,463),self.t('退出'),('exit',None),size=18)

    def dashboard(self):
        identity=load_identity()
        status=self.preset_status(load_status().get('text'))
        self.heading(self.t("我的档案"), self.t("上滑查看完整档案"))
        self.button((286,29,381,70),self.t("设置"),("settings",None),size=17)
        self.button((389,29,477,70),self.t("使用指南"),("guide",None),size=17)
        self.button((485,29,606,70),self.t("编辑档案"),("upload","identity"),True,17)
        self.profile_tabs()
        self.desktop_controls()
        age = str(identity['age']) + self.t(' 岁') if 'age' in identity else ''
        details,height = self.reading_layout((
            (self.t('姓名或称呼'),identity.get('name') or self.t('待填写')),
            (self.t('年龄'),age or self.t('待填写')),
            (self.t('职业'),identity.get('profession') or self.t('待填写')),
            (self.t('所在城市'),identity.get('city') or self.t('待填写')),
            (self.t('兴趣爱好'),identity.get('interests') or self.t('待填写')),
            (self.t('近期在忙'),identity.get('focus') or self.t('待填写')),
            (self.t('沟通偏好'),identity.get('preference') or self.t('待填写')),
            (self.t('当前状态'),status or self.t('待记录')),
        ),279)

        def render(shift, view):
            if shift+262 >= 0:
                self.dashboard_summary(identity,status,age,shift)
            self.reading_cards(details,shift,view)

        self.scroll_view(height,render)

    def desktop_controls(self):
        desktop=read_desktop()
        state=desktop.get('state','off')
        status={
            'off':self.t('点龙虾说话'),'starting':self.t('唤醒准备中'),'waiting':self.t('喊「小龙虾」'),
            'wake_sound':self.t('检测到声音'),
            'connecting':self.t('语音连接中'),'listening':self.t('我在听'),'hearing':self.t('听到你了'),
            'speaking':self.t('小龙虾在说'),
            'camera':self.t('摄像头使用中'),'recognizing':self.t('已取景·识别中'),'error':self.t('点龙虾重试'),'paused':self.t('桌面语音暂停'),
        }.get(state,self.t('点龙虾说话'))
        if state=='waiting':
            status=load_wake_words()[self.interface_language]
        self.block(283,112,status,117,15,1,BLUE)
        self.button((397,98,530,141),self.t('唤醒设置'),('open_wake_settings',None),size=15)

    def settings(self):
        self.heading(self.t('设置'), self.t('语音默认跟随界面语言。'))
        self.back_button(self.settings_return)
        for y, key, label, detail in (
            (101, 'interface', '界面语言', '适用于菜单、使用指南和扫码编辑页。'),
            (225, 'voice', '语音语言', '默认跟随界面，也可以指定语音语言。'),
        ):
            self.rect((18,y,622,y+116),PAPER,13,LINE)
            self.text(34,y+11,self.t(label),22)
            self.text(34,y+40,self.t(detail),16,MUTED)
            names=('简体中文' if self.interface_language=='zh' else 'Simplified Chinese','English')
            if key=='interface':
                choices=zip((34,324),LANGUAGES,names)
                selected=self.interface_language
                width=271
            else:
                choices=zip((34,228,421),('auto',*LANGUAGES),(self.t('跟随界面'),*names))
                selected=self.preferences['voice_mode']
                width=174
            for x, language, name in choices:
                self.button((x,y+66,x+width,y+104),name,('language',(key,language)),selected==language,16)
        self.rect((18,348,622,416),PAPER,13,LINE)
        self.text(34,357,self.t('语音切换界面'),16,BLUE)
        self.button((463,354,605,382),self.t('唤醒词'),('open_wake_settings',None),size=15)
        if self.settings_note:
            self.text(34,383,self.t(self.settings_note),16,AMBER)
        else:
            self.text(34,383,self.t('对小龙虾说：「切换成中文」或「切换成英文」。'),17,INK)

    def language_setup(self):
        self.text(320,78,'选择语言',35,INK,'mm')
        self.text(320,122,'Choose your language',24,MUTED,'mm')
        for x,label,description,language in (
            (38,'简体中文','用中文开始','zh'),
            (329,'English','Start in English','en'),
        ):
            box=(x,179,x+273,314)
            self.rect(box,PAPER,23)
            self.text(x+136,224,label,31,BLUE,'mm')
            self.text(x+136,275,description,17,MUTED,'mm')
            self.controls.append((box,('choose_initial_language',language)))
        if self.language_setup_error:
            self.text(320,366,'请重试 / Please try again',17,AMBER,'mm')
        self.button((244,395,396,445),'退出 / Exit',('exit',None),size=16)

    def wake_settings(self):
        self.heading(self.t('唤醒词'),self.t('说出任一唤醒词，也可以点小龙虾开始。'))
        self.back_button(self.wake_settings_return)
        words=load_wake_words()
        self.rect((18,101,622,262),PAPER,14,LINE)
        for index,(key,label) in enumerate((('zh','中文唤醒词'),('en','英文唤醒词'))):
            y=119+index*62
            self.text(36,y,self.t(label),16,MUTED)
            self.block(208,y-2,words[key],337,23,1)
        enabled=read_desktop().get('enabled',True)
        state=self.t('语音唤醒已开启' if enabled else '语音唤醒已关闭')
        self.text(35,240,state,15,BLUE if enabled else AMBER)
        self.button((28,291,295,340),self.t('关闭语音唤醒' if enabled else '开启语音唤醒'),
                    ('desktop','wake-off' if enabled else 'wake-on'),not enabled,17)
        self.button((317,291,611,340),self.t('扫码更改唤醒词'),('upload','wake'),True,17)
        self.text(31,369,self.t('手机和松果 CAM 连接同一个 Wi-Fi。'),16,MUTED)

    def desktop_overlay(self, state, now):
        explore=self.page=='explore'
        cx,cy=self.desktop_pet_positions.get('explore',(522,185)) if explore else self.desktop_pet_center()
        desktop_state=state.get('state')
        mood=desktop_state if desktop_state in PET_STATES else 'listening' if desktop_state in ('camera','recognizing') else 'idle'
        if desktop_state=='starting':
            mood='connecting'
        greeted=self.pet_greeted if explore else self.desktop_greeted
        if explore:
            stage(self.draw,(cx,cy),59,now*.6)
        size=151 if explore else 66 if self.page in PET_POSITIONS else 80
        paint_pet(self.frame,(cx,cy),size,now,mood,greeted)
        badge=pet_badge(self.t('唤醒准备中' if desktop_state=='starting' else PET_STATES[mood][0]),mood,self.font(12))
        if self.page in PET_POSITIONS and 165<cx<WIDTH:
            bx=max(12,cx-size//2-badge.width-4)
            by=max(12,cy-13)
        else:
            bx=max(12,min(WIDTH-badge.width-12,cx-badge.width//2))
            by=min(394,cy+size//2+3)
        self.frame.paste(badge,(bx,by),badge)
        radius=round(.43*size)
        self.desktop_pet_hit=(cx-radius,cy-radius,cx+radius,cy+radius)
        caption=state.get('caption','')
        key=state.get('caption_id','')
        reply=bool(caption and key and self.dismissed_caption!=key)
        if not reply:
            if greeted is None or now-greeted>=2:
                return
            caption=self.t('嗨，我在呢！')
        width=360 if reply else 190
        x=cx-width-16 if cx>=410 else cx+36
        x=max(12,min(WIDTH-width-12,x))
        rows=self.wrap(caption,width-28,17)[-8:]
        height=43+len(rows)*23
        y=max(9,min(418-height,cy+size//2+32))
        caption_bubble(self.frame,x,y,width,rows,self.t('小龙虾'),self.font(17),self.font(14),
                       tip_x=cx if y>=cy+18 else None,close=reply)
        if reply:
            self.controls.insert(0,((x+width-44,y,x+width,y+37),('dismiss_caption',key)))

    def dashboard_summary(self, identity, status, age, shift):
        self.rect((18,6+shift,619,105+shift),PAPER,13,LINE)
        self.rect((33,23+shift,99,89+shift),TINT,16)
        initial = identity.get('name','')[:1] or ('M' if self.interface_language == 'en' else '我')
        self.text(66,55+shift,initial,30,BLUE,'mm')
        self.block(115,15+shift,identity.get('name') or self.t('填写你的称呼'),485,28,1)
        summary = ' · '.join(filter(None,(identity.get('profession'),age,identity.get('city'))))
        self.block(116,52+shift,summary or self.t('添加职业、年龄和所在城市'),486,17,1,MUTED)
        self.block(116,76+shift,identity.get('interests') or self.t('也可以记下你的兴趣'),486,16,1,MUTED)
        for x,label,value,action in (
            (18,self.t('近期在忙'),identity.get('focus') or self.t('添加一个最近在做的事'),('upload','identity')),
            (324,self.t('当前状态'),status or self.t('点一下，记录今天的感受'),('page','status_page')),
        ):
            box=(x,118+shift,x+295,202+shift)
            self.rect(box,PAPER,12,LINE)
            self.text(x+13,129+shift,label,18,BLUE)
            self.text(x+280,132+shift,self.t('更新'),15,MUTED,'rt')
            self.block(x+13,154+shift,value,270,16,2,MUTED)
            self.controls.append((box,action))
        self.button((18,216+shift,315,262+shift),self.t('背景资料'),('page','profile'))
        self.button((324,216+shift,619,262+shift),self.t('个人记忆'),('page','recent'))

    def profile_tabs(self):
        self.button((18,98,148,141),self.t("基本信息"),("page","dashboard"),self.page=="dashboard",18)
        self.button((158,98,268,141),self.t("健康"),("page","health"),self.page=="health",18)

    def health(self):
        self.heading(self.t("健康面板"), self.t("生理读数为演示数据"))
        self.back_button('dashboard')
        self.profile_tabs()
        for i, (key, entry) in enumerate(self.data["metrics"].items()):
            x, y = 18 + i % 2 * 306, 150 + i // 2 * 53
            box = (x, y, x+298, y+47)
            self.rect(box, PAPER if key != self.metric else "#f8fdf9", 11, LINE if key != self.metric else BLUE)
            self.text(x+12, y+16, entry["name"], 17, MUTED)
            self.text(x+145, y+10, entry["display"], 22, entry["color"],"mt")
            self.text(x+286, y+18, entry['time'] + self.t(' · 模拟'), 14, AMBER, "rt")
            self.controls.append((box, ("metric", key)))
        self.trend()

    def trend(self):
        key = self.metric
        entry = self.data["metrics"][key]
        self.rect((18, 257, 622, 414), PAPER, 12, LINE)
        title = entry['name'] + (' trend' if self.interface_language == 'en' else '趋势')
        self.text(31, 268, title, 22)
        self.text(46+self.font(22).getlength(title), 275, self.t("模拟读数"), 16, AMBER)
        for i, (item, label) in enumerate((("day", self.t("24 小时")), ("week", self.t("7 天")))):
            self.button((432+i*88, 265, 514+i*88, 299), label, ("range", item), item == self.range, 16)
        x0, x1, top, bottom = 72, 599, 308, 385
        minimum, maximum = entry["min"], entry["max"]
        for level in (minimum, (minimum+maximum)/2, maximum):
            y = round(bottom - (level-minimum)/(maximum-minimum)*(bottom-top))
            self.draw.line((x0, y, x1, y), LINE)
            self.text(x0-9, y, f"{level:g}", 14, MUTED, "rm")
        week = self.range == "week"
        labels = [date[5:].replace("-", "/") for date in self.data["days"]] if week else ["00:00", "04:00", "08:00", "12:00", "16:00", "20:00", "24:00"]
        for i, label in enumerate(labels):
            self.text(x0 + (x1-x0)*i/(len(labels)-1), 392, label, 14, MUTED, "mt")
        previous = None
        for index, value in entry[self.range]:
            if key == "sleep":
                value /= 60
            x = x0 + (x1-x0)*index/(6 if week else 1440)
            y = bottom - (value-minimum)/(maximum-minimum)*(bottom-top)
            if key == "sleep":
                if week:
                    self.draw.rectangle((x-8, y, x+8, bottom), fill="#dfdaee")
                else:
                    start = x0 + (x1-x0)*max(0, index - value*60)/1440
                    self.draw.rectangle((start, y, x, bottom), fill="#dfdaee")
            elif key != "glucose" and previous and (week or index-previous[2] <= 150):
                self.draw.line((previous[0], previous[1], x, y), entry["color"], width=2)
            self.draw.ellipse((x-3, y-3, x+3, y+3), PAPER, entry["color"], width=2)
            previous = x, y, index

    def profile(self):
        self.heading(self.t("背景资料"), self.t("上下滑动查看完整正文") if self.imported else self.t("上传资料后，实时探索会参考"))
        self.button((281,29,382,70),self.t("使用指南"),("guide",None),size=17)
        self.button((391,29,492,70),self.t("上传资料"),("upload","background"),True,17)
        self.back_button('dashboard')
        cards,height = self.reading_layout((
            (self.t("本人背景"),self.imported.get("background",self.t("可导入 PDF、Word、TXT、Markdown。"))),
            (self.t("本人近况"),self.imported.get("recent",self.t("可单独导入近况，或在探索时直接说。"))),
        ),6)
        self.document_targets = {'background':0,'recent':cards[1][0]-6}
        self.button((18,98,148,141),self.t('背景正文'),('document','background'),size=18)
        self.button((158,98,288,141),self.t('近况正文'),('document','recent'),size=18)
        self.scroll_view(height,lambda shift,view:self.reading_cards(cards,shift,view))

    def status_page(self):
        self.heading(self.t('我的当前状态'),self.t('点选常用状态，或扫码输入自定义状态。'))
        self.back_button('dashboard')
        status=load_status()
        self.rect((18,101,622,196),PAPER,13,LINE)
        if status:
            self.text(32,111,status['updated_at'][0:16].replace('T',' ')+' · '+self.t(status.get('source','本人填写')),16,MUTED)
            self.block(32,141,self.preset_status(status['text']),564,20,2)
        else:
            self.text(32,136,self.t('还没有填写当前状态。'),22,MUTED)
        for i, label in enumerate(STATUS_PRESETS):
            x=18+(i%2)*307
            y=212+(i//2)*51
            self.button((x,y,x+298,y+43),self.t(label),('save_status',label),status.get('text')==label)
        self.text(24,326,self.t(self.status_note or '保存后，下一轮实时探索会参考这条状态。'),17,MUTED)
        self.button((344,363,621,407),self.t('扫码输入自定义状态'),('upload','status'),True,18)

    def preset_status(self, text):
        return self.t(text) if text in STATUS_PRESETS else text

    def tutorial(self):
        language_page={'key':'language','scene':self.t('动口切换语言'),
                       'title':self.t('对小龙虾说一句'),
                       'value':self.t('点小龙虾后说切换指令。界面和语音一起切换，也可以单独指定语音。'),
                       'example':self.t('“切换成英文。”'),
                       'hint':self.t('也可以在「设置」手动选择界面和语音语言。')}
        more_page={'key':'more','scene':self.t('再看看面板'),
                   'title':self.t('健康与百宝商城'),
                   'value':self.t('健康页可看示例读数。百宝商城可以预览即将推出的服务。'),
                   'example':self.t('打开健康，点击一项读数查看趋势。'),
                   'hint':self.t('想再看一遍？回到「我的档案」点「使用指南」。')}
        tour=(*self.data['guide'][:4],language_page,*self.data['guide'][4:],more_page)
        current = tour[self.tour_page]
        self.guide_scene=current['key']
        self.heading(self.t('认识 LifePanel'), f'{current["scene"]}  ·  {self.tour_page+1} / {len(tour)}')
        self.button((306,29,401,70),self.t('静音' if self.guide_sound else '开启旁白'),('tour_sound',None),size=16)
        self.button((409,29,509,70),self.t('设置'),('settings',None),size=17)
        self.button((518,29,605,70),self.t('退出'),('exit',None),size=18)
        self.rect((18,104,622,359),PAPER,15,LINE)
        now=monotonic()
        if self.guide_started_at is None:
            self.guide_started_at=now
        narration_duration=clip_duration(self.guide_scene,self.interface_language) if self.guide_sound else 0
        self.guide_animation_duration=max(GUIDE_DURATION,min(8.0,narration_duration*.58))
        elapsed=(now-self.guide_started_at)*GUIDE_DURATION/self.guide_animation_duration
        illustration=guide_frame(self.guide_scene,self.interface_language,min(GUIDE_DURATION,elapsed),self.font_path)
        self.frame.paste(illustration,(35,128))
        self.block(301,125,current['title'],302,25,1,BLUE)
        self.block(302,162,current['value'],291,17,3)
        self.rect((297,245,604,339),TINT,9)
        self.text(309,255,self.t('场景示例'),15,BLUE)
        self.button((515,252,591,276),self.t('重播'),('tour_replay',None),size=13)
        self.block(309,279,current['example'],280,17,3)
        self.block(23,375,current['hint'],594,17,1,MUTED)
        if current['key']=='explore':
            self.block(23,397,self.t('对小龙虾说：「切换成中文」或「切换成英文」。'),594,15,1,BLUE)
        self.button((20,417,153,468),self.t('跳过') if self.tour_first_run else self.t('返回上一级'),('finish_guide',None),size=17)
        if self.tour_page:
            self.button((280,417,425,468),self.t('上一页'),('tour',-1))
        last = self.tour_page == len(tour)-1
        self.button((439,417,621,468),self.t('进入 LifePanel') if last else self.t('下一页'),('finish_guide' if last else 'tour',1),True)

    def upload(self):
        titles = {'identity':self.t('编辑基础档案'), 'background':self.t('上传背景资料'),
                  'status':self.t('填写当前状态'),'wake':self.t('扫码更改唤醒词')}
        hint = self.t('手机识别文档后，可核对并填写档案') if self.upload_kind=='background' else self.t('使用与松果 CAM 连接同一个 Wi-Fi 的手机或电脑')
        self.heading(titles[self.upload_kind],hint)
        self.back_button(self.upload_return)
        if self.transfer.complete:
            result = self.transfer.complete
            if result in ('background','recent'):
                updated = imported_context(load_config())
                if updated != self.imported:
                    self.imported = updated
                    self.scroll_offsets['profile'] = 0
            self.text(42,162,self.t('已保存到松果 CAM'),26,BLUE)
            message='新的唤醒词已生效。' if result=='wake' else '下一轮探索会参考刚更新的内容。'
            self.text(42,213,self.t(message),20,MUTED)
        else:
            if self.qr and self.transfer.code and time() <= self.transfer.expires:
                self.frame.paste(self.qr,(44,105))
                self.text(360,135,self.t('手机扫码打开'),24)
                self.text(360,177,self.t('也可在电脑打开以下地址'),17,MUTED)
                url = self.transfer.link(self.upload_kind,self.interface_language)
                self.block(360,205,url,243,16,2,BLUE)
                self.block(360,257,self.t('编辑码 ')+self.transfer.code,243,16,2,BLUE)
                self.text(360,310,self.t('编辑码一次有效，十分钟过期。'),16,MUTED)
            else:
                self.text(42,164,self.t(self.upload_note or '编辑码已过期。'),20,AMBER)
                self.button((43,222,227,272),self.t('重新生成'),('upload',self.upload_kind),True)
        if self.transfer.complete:
            self.button((340,354,606,402),self.t('完成并返回'),('page',self.upload_return),True)

    def recent(self):
        self.heading(self.t('个人记忆'),self.t('聊天要点 · 每条保留 60 分钟'))
        self.button((378,29,492,70),self.t('已归档'),('page','history'),size=17)
        self.back_button('dashboard')
        try:
            notes = self.recent_context.recent(limit=4,offset=self.history_page*3) if self.recent_context else []
        except SQLiteError:
            self.text(32,145,self.t('暂时读不到最近对话，请稍后再看。'),20,MUTED)
            return
        if not notes:
            self.text(32,142,self.t('近一小时暂无对话要点'),25)
            self.block(32,189,self.t('去「实时探索」说说刚做的事、接下来的计划，或者有什么难处。'),555,20,2,MUTED)
        for i,item in enumerate(notes[:3]):
            y=103+i*84
            self.rect((18,y,622,y+77),PAPER,11,LINE)
            self.text(33,y+9,str(item['minutes_ago'])+self.t(' 分钟前') if item['minutes_ago'] else self.t('刚刚'),15,MUTED)
            self.block(33,y+31,item['text'],570,17,2)
        if self.history_page:
            self.button((19,365,145,408),self.t('上一页'),('history',-1))
        if len(notes)>3:
            self.button((493,365,621,408),self.t('下一页'),('history',1))

    def history(self):
        self.heading(self.t('已归档记忆'),self.t('本人饮食和活动 · 已完成与计划'))
        self.button((376,29,491,70),self.t('演示时间线'),('page','timeline'),size=17)
        self.back_button('recent')
        records = self.memory.history(limit=4,offset=self.history_page*3) if self.memory else []
        if not records:
            self.text(32,147,self.t('还没有个人记录'),26)
            self.block(32,194,self.t('进入实时探索，说“我中午吃了面”或“我今晚打算去散步”。'),545,21,3,MUTED)
        for i,item in enumerate(records[:3]):
            y = 99+i*84
            self.rect((18,y,622,y+77),PAPER,11,LINE)
            at = item['event_date'] + (f"  {item['event_time']}" if item['event_time'] else '')
            self.text(32,y+9,at,16,MUTED)
            label = (self.t('饮食') if item['kind'] == 'meal' else self.t('活动')) + (self.t(' · 已完成') if item['state'] == 'done' else self.t(' · 计划'))
            self.text(604,y+10,label,16,BLUE if item['state'] == 'done' else AMBER,'rt')
            self.block(32,y+33,item['summary'],568,21,1)
        if self.history_page:
            self.button((19,365,145,408),self.t('上一页'),('history',-1))
        if len(records)>3:
            self.button((493,365,621,408),self.t('下一页'),('history',1))

    def timeline(self):
        events = [entry for entry in self.data["events"] if self.range == "week" or entry["day"] == self.data["lastDay"]]
        start = self.event_page * 3
        period = self.t('最近 7 天' if self.range == 'week' else '最近 24 小时')
        self.heading(self.t("生活时间线"), f"{period}  /  {len(events)}" + self.t(' 条演示记录'))
        self.back_button('history')
        for i, item in enumerate(events[start:start+3]):
            y = 100+i*85
            self.rect((18, y, 622, y+77), PAPER, 10, LINE)
            time = f"{item['minute']//60:02}:{item['minute']%60:02}"
            self.text(31, y+11, f"{item['day'][5:]}  {time}", 16, MUTED)
            self.text(158, y+10, item["title"], 22)
            self.text(607, y+13, item["source"], 16, AMBER, "rt")
            self.block(32, y+45, item["note"], 560, 18, 1, MUTED)
        if self.event_page > 0:
            self.button((19, 362, 145, 406), self.t("上一页"), ("events", -1))
        if start+3 < len(events):
            self.button((494, 362, 620, 406), self.t("下一页"), ("events", 1))

    def home(self):
        desktop=read_desktop()
        jobs=desktop.get('jobs',[])
        subtitle=self.t('爸爸、妈妈和我的小龙虾 · OpenClaw 已连接') if desktop.get('agent_backend')=='openclaw' else self.t('爸爸、妈妈和我的小龙虾')
        self.heading(self.t('家庭'),subtitle)
        for index,(key,label) in enumerate((('chat',self.t('家庭群')),('questions',self.t('代问记录')))):
            x=20+index*130
            self.button((x,98,x+120,136),label,('family_view',key),key==self.family_view,17)
        if self.family_view=='questions':
            self.family_questions(jobs)
            return
        demo=desktop.get('family_demo')
        if demo and self.memory and not self.family_count:
            start_family_group()
        group=demo_group() if demo else []
        self.family_count=len(group)
        if not group:
            self.block(31,169,self.t('群里暂时没有消息。你可以和小龙虾聊聊家人的近况。'),552,20,3,MUTED)
            return
        viewport=SCROLL_AREAS['home'][1]-SCROLL_AREAS['home'][0]
        height=84*len(group)
        if height>viewport:
            height+=viewport%84
        if height!=self.family_chat_height:
            if self.scroll_offsets['home']>=self.family_chat_height-viewport-4:
                self.scroll_offsets['home']=max(0,height-viewport)
            self.family_chat_height=height

        def render(shift,view):
            for index,(_,role,_,text) in enumerate(group):
                y=4+index*84+shift
                if y+75>=0 and y<view.height:
                    self.bubble(y,self.t(FAMILY_NAMES.get(role,'我的小龙虾')),self.t(text),role)

        self.scroll_view(height,render)

    def family_questions(self, jobs):
        if not jobs:
            self.block(31,165,self.t('直接问小龙虾「妈妈在做什么」或「我父母今天怎么安排」。家人的答复会显示在这里。'),552,20,3,MUTED)
            return

        def render(shift,view):
            for index,job in enumerate(reversed(jobs)):
                y=4+134*index+shift
                if y+125<0 or y>=view.height:
                    continue
                self.rect((18,y,622,y+125),PAPER,12,LINE)
                role = self.t(FAMILY_NAMES.get(job.get('role'),'家人'))
                peer = f"{role}’s Agent" if self.interface_language == 'en' else role+'的 Agent'
                caption=self.t('我的小龙虾')+' → '+peer
                if job.get('demo'):
                    caption += ' · ' + ('Demo' if self.interface_language == 'en' else '本机示例')
                elif job.get('source') == 'openclaw':
                    caption += ' · OpenClaw'
                self.text(33,y+9,caption,16,BLUE)
                self.block(33,y+35,job.get('question',''),555,18,1)
                status=job.get('reply','')
                if job.get('state')=='failed' and self.interface_language=='en':
                    status=self.t('家庭 Agent 暂时没有可播报的回复。')
                elif job.get('state') not in ('done','failed'):
                    status=self.t('等待家人回复')
                self.block(33,y+64,status,555,17,2,MUTED)

        self.scroll_view(134*len(jobs),render)

    def bubble(self, y, name, body, role):
        fill={'owner':TINT,'mom':'#fff8ef'}.get(role,PAPER)
        self.rect((18,y,622,y+75),fill,11,LINE)
        self.text(31,y+8,name,16,MUTED)
        self.block(31,y+31,body,572,18,2)

    def shop(self):
        self.heading(self.t('百宝商城'), self.t('为生活准备的可选服务 · 筹备中'))
        for i, addon in enumerate(self.data['addons']):
            x, y = 18+306*(i%2), 100+106*(i//2)
            box = (x,y,x+298,y+99)
            self.rect(box,PAPER,12,LINE)
            self.text(x+14,y+16,addon['name'],22,BLUE)
            self.text(x+14,y+60,addon['summary'],17,MUTED)
            self.controls.append((box,('addon',i)))

    def addon(self):
        item = self.data['addons'][self.addon_index]
        self.heading(item['name'], self.t('百宝商城 · 筹备中'))
        self.back_button('shop')
        self.rect((18,111,622,338),PAPER,13,LINE)
        self.text(42,137,self.t('服务内容'),24,BLUE)
        self.block(42,191,item['detail'],546,23,3)

    def explore(self):
        self.heading(self.t('实时探索'), self.t('用语音聊天，也可以把镜头对准你看到的东西。'))
        for i,(label,value) in enumerate((
            (self.t('纯语音'),self.t('聊天、记饮食，或者问问近况')),
            (self.t('语音＋画面'),self.t('把镜头对准物品，直接开口提问')),
            (self.t('本轮资料'),self.t('参考背景和近一小时对话要点')),
        )):
            y = 102+i*66
            self.rect((18,y,405,y+57),PAPER,10,LINE)
            self.text(32,y+19,label,17,BLUE)
            self.block(161,y+11,value,226,16,2)
        self.block(28,316,self.t(self.note or '要换模式，先退出当前对话。'),584,17,2,AMBER if self.note else MUTED)
        self.button((19,365,270,409),self.t('开始纯语音'),('explore','audio'))
        self.button((282,365,621,409),self.t('打开相机并开始对话'),('explore','video'),True)

    def starting(self):
        label = self.t(MODE_LABEL[self.action])
        self.heading(('Starting ' if self.interface_language == 'en' else '正在启动') + label,
                     self.t('正在连接新的实时会话'))

    def paint(self, overlay=True):
        self.controls.clear()
        frame = backdrop().copy()
        self.frame = frame
        self.draw = ImageDraw.Draw(frame,'RGBA')
        getattr(self,self.page)()
        if self.page not in ('tutorial','starting','language_setup'):
            self.nav()
        self.desktop_pet_hit=None
        if overlay and self.page!='language_setup':
            self.desktop_overlay(read_desktop(),monotonic())
        return frame

    def compose(self, base, controls, desktop, now):
        self.controls=list(controls)
        self.frame=base.copy()
        self.draw=ImageDraw.Draw(self.frame,'RGBA')
        self.desktop_pet_hit=None
        if self.page!='language_setup':
            self.desktop_overlay(desktop,now)
        return self.frame

    def touch_sample(self, x, y, pressed):
        if not pressed:
            self.pointer_down = False
            if self.desktop_pet_drag is not None:
                _,_,_,_,dragged=self.desktop_pet_drag
                self.desktop_pet_drag=None
                if not dragged:
                    if self.page=='explore':
                        self.action='video'
                        return True
                    state=read_desktop().get('state')
                    self.desktop_greeted=monotonic()
                    if self.page=='tutorial':
                        self.guide_interrupted=True
                    request_desktop('stop' if state in ('listening','hearing','camera','connecting','speaking') else 'talk')
                return True
            pointer,self.pointer = self.pointer,None
            if pointer is not None and not self.swiping and pointer[0]==self.page:
                return self.touch(pointer[1],pointer[2])
            return False

        if not self.pointer_down:
            self.pointer_down = True
            if self.desktop_pet_hit is not None:
                x0,y0,x1,y1=self.desktop_pet_hit
                if x0<=x<=x1 and y0<=y<=y1:
                    cx,cy=self.desktop_pet_center() if self.page!='explore' else self.desktop_pet_positions.get('explore',(522,185))
                    self.desktop_pet_drag=(x,y,cx,cy,False)
                    return False
            area = SCROLL_AREAS.get(self.page)
            if area is None or not (0<=x<WIDTH and area[0]<=y<area[1]):
                return self.touch(x,y)
            self.pointer = (self.page,x,y,self.scroll_offsets[self.page])
            self.swiping = False
        if self.desktop_pet_drag is not None:
            start_x,start_y,origin_x,origin_y,dragged=self.desktop_pet_drag
            dx,dy=x-start_x,y-start_y
            if dragged or max(abs(dx),abs(dy))>=SWIPE_THRESHOLD:
                self.desktop_pet_drag=(start_x,start_y,origin_x,origin_y,True)
                self.desktop_pet_positions[self.page]=(round(max(43,min(597,origin_x+dx))),round(max(62,min(379,origin_y+dy))))
                return True
            return False
        if self.pointer is None or self.pointer[0]!=self.page:
            return False

        _,start_x,start_y,start_offset = self.pointer
        delta = y-start_y
        if max(abs(x-start_x),abs(delta))>=SWIPE_THRESHOLD:
            self.swiping = True
        if not self.swiping:
            return False
        if start_x>=623 and self.scroll_limit:
            top,bottom = SCROLL_AREAS[self.page]
            span = bottom-top
            thumb = max(27,round(span*span/(span+self.scroll_limit)))
            changed=self.scroll_to(start_offset+delta*self.scroll_limit/max(1,span-thumb))
        else:
            changed=self.scroll_to(start_offset-delta)
        if changed:
            self.scroll_gesture_at=monotonic()
        return changed

    def touch(self, x, y):
        for (x0,y0,x1,y1), (action,value) in self.controls:
            if not (x0 <= x <= x1 and y0 <= y <= y1):
                continue
            if action == "page":
                previous_page = self.page
                if previous_page == 'upload':
                    self.transfer.revoke()
                self.page = value
                if value=='tutorial' and previous_page!='tutorial':
                    self.guide_started_at=None
                    self.guide_interrupted=False
                if value == 'home':
                    self.family_view = 'chat'
                    self.family_chat_height = 0
                if value in ('history','recent') and previous_page != 'timeline':
                    self.history_page = 0
            elif action == 'settings':
                self.settings_return = self.page
                self.settings_note = ''
                self.page = 'settings'
            elif action == 'open_wake_settings':
                self.wake_settings_return=self.page
                self.page='wake_settings'
            elif action == 'choose_initial_language':
                try:
                    self.apply_preferences(save_preference('interface',value,initial=True))
                    if self.memory:
                        finish_guide(marker=LANGUAGE_SETUP)
                except (OSError,ValueError):
                    self.language_setup_error=True
                else:
                    self.guide_started_at=None
                    self.page='tutorial' if self.tour_first_run else 'dashboard'
            elif action == 'language':
                key, language = value
                try:
                    self.apply_preferences(save_preference(key,language))
                except (ValueError,OSError):
                    self.settings_note = '语言设置未保存，请重试。'
                else:
                    self.settings_note = ''
            elif action == 'guide':
                self.tour_page = 0
                self.guide_started_at = None
                self.guide_interrupted = False
                self.tour_return = self.page
                self.tour_first_run = False
                self.page = 'tutorial'
            elif action == 'tour':
                self.tour_page += value
                self.guide_started_at = None
                self.guide_interrupted = False
            elif action == 'tour_replay':
                self.guide_started_at = None
                self.guide_interrupted = False
            elif action == 'tour_sound':
                self.guide_sound = not self.guide_sound
                if self.guide_sound:
                    self.guide_started_at = None
                    self.guide_interrupted = False
            elif action == 'finish_guide':
                if self.memory:
                    finish_guide()
                self.page = self.tour_return
            elif action == 'upload':
                if self.page != 'upload':
                    self.upload_return = self.page
                self.page = 'upload'
                self.upload_kind = value
                self.upload_note = ''
                self.qr = None
                try:
                    self.transfer.start()
                    link = self.transfer.issue(value,self.interface_language)
                    self.qr = qr_image(link)
                except (OSError, ValueError, SubprocessError):
                    self.upload_note = '请先连接 Wi-Fi，再生成编辑码。'
            elif action == 'document':
                self.scroll_to(self.document_targets[value])
            elif action == 'desktop':
                request_desktop(value)
            elif action == 'family_view':
                self.family_view=value
                self.scroll_offsets['home']=0
                self.family_chat_height=0
            elif action == 'dismiss_caption':
                self.dismissed_caption=value
            elif action in {"metric", "range"}:
                setattr(self,action,value)
                if action == "range":
                    self.event_page = 0
            elif action == "events":
                self.event_page += value
            elif action == 'history':
                self.history_page += value
            elif action == 'addon':
                self.addon_index = value
                self.page = 'addon'
            elif action == 'explore':
                self.action = value
            elif action == 'save_status':
                try:
                    save_status(value)
                    self.status_note = '已保存。'
                except (ValueError,OSError):
                    self.status_note = '未保存，请重试。'
            elif action == 'exit':
                self.action = 'exit'
            return True
        return False


def icon(path):
    image = Image.new("RGBA", (96,96), (0,0,0,0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0,0,95,95), radius=25, fill=BLUE)
    for i, height in enumerate((24,43,32)):
        x = 28 + i*16
        draw.rounded_rectangle((x,48-height//2,x+8,48+height//2),radius=4,fill="#aee7c9")
    image.save(path)


def run_device(panel, animate_launch=True):
    from maix import app, display, image, touchscreen
    from maix import time as maix_time

    lcd = display.Display()
    touch = touchscreen.TouchScreen()
    width, height = lcd.width(), lcd.height()
    scale = min(width/WIDTH,height/HEIGHT)
    draw_width, draw_height = round(WIDTH*scale), round(HEIGHT*scale)
    left, top = (width-draw_width)//2, (height-draw_height)//2
    dirty,last_render,last_content,last_screen=True,0,0,''
    panel.pointer_down = True
    last_desktop = {}
    next_desktop_check = 0
    next_language_check = 0
    desktop_ready = False
    base,last_frame,transition_from=None,None,None
    base_controls=()
    transition_at=0
    view_key=None
    zooming=False
    narrator=GuideAudio()
    narration_key=None
    closing=False
    state_update(f"panel ready {width}x{height}")
    def close_panel(_signal,_frame):
        nonlocal closing
        closing=True

    previous_handler=signal.signal(signal.SIGTERM,close_panel)

    def show_frame(frame):
        if (width,height) != (WIDTH,HEIGHT):
            output = Image.new("RGB", (width,height), BG)
            output.paste(frame.resize((draw_width,draw_height),Image.Resampling.BILINEAR),(left,top))
            frame = output
        lcd.show(image.from_bytes(width,height,image.Format.FMT_RGB888,frame.tobytes()))

    try:
        if animate_launch:
            start=monotonic()
            narrator.reserve()
            if panel.page=='language_setup':
                narrator.start_file(HERE/'narration'/'startup.wav')
            else:
                narrator.start('welcome',panel.interface_language)
            while not closing and not app.need_exit():
                elapsed=monotonic()-start
                narrator.update(read_desktop().get('state')=='paused')
                splash_done=elapsed>=SPLASH_DURATION and (not narrator.active or elapsed>=3.45)
                if splash_done or touch.read()[2]:
                    break
                last_frame=splash(min(1,elapsed/SPLASH_DURATION),panel.font_path)
                show_frame(last_frame)
                maix_time.sleep_ms(45)
            narrator.stop()
        while not closing and not app.need_exit() and not panel.action:
            now = monotonic()
            if now>=next_language_check:
                next_language_check=now+.25
                dirty=panel.apply_preferences(load_preferences()) or dirty
            interval = {'upload':0.75,'recent':15}.get(panel.page)
            if now>=next_desktop_check:
                next_desktop_check=now+.14
                desktop=read_desktop()
                if desktop!=last_desktop:
                    last_desktop=desktop
                    if panel.page in ('dashboard','home','wake_settings'):
                        dirty=True
                if (panel.page=='home' and panel.family_view=='chat' and desktop.get('family_demo')
                        and len(demo_group())!=panel.family_count):
                    dirty=True
            if interval and now-last_content>interval:
                dirty = True
            if (panel.page=='tutorial' and panel.guide_started_at is not None
                    and last_content<panel.guide_started_at+panel.guide_animation_duration and now-last_content>.10):
                dirty=True
            motion=panel.page in SCROLL_AREAS and now-panel.scroll_gesture_at<.22
            if (motion or zooming!=motion) and now-last_content>.052:
                dirty=True
            current=(panel.page,panel.tour_page,panel.family_view,panel.interface_language)
            if current!=view_key:
                transition_from,transition_at=last_frame,now
                view_key=current
            if dirty:
                base=panel.paint(overlay=False)
                base_controls=tuple(panel.controls)
                zooming=motion
                last_content=now
            frame_interval=.074 if last_desktop.get('state') in ('listening','hearing','speaking','camera') or panel.page=='explore' else .115
            transitioning=transition_from is not None and now-transition_at<.20
            if transition_from is not None:
                frame_interval=.045
            if dirty or now-last_render>frame_interval:
                frame=panel.compose(base,base_controls,last_desktop,now)
                if transitioning:
                    progress=min(1.0,(now-transition_at)/.20)
                    amount=1-.75*(1-progress)**2
                    frame=Image.blend(transition_from,frame,amount)
                else:
                    transition_from=None
                show_frame(frame)
                last_frame=frame
                if not desktop_ready and panel.page not in ('starting','language_setup'):
                    PANEL_READY.touch(mode=0o600)
                    desktop_ready=True
                if panel.page != last_screen:
                    state_update(f"panel {panel.page} {width}x{height}")
                    last_screen = panel.page
                last_render = monotonic()
                dirty = False
            if panel.page=='tutorial' and panel.guide_sound and not panel.guide_interrupted:
                current_narration=(panel.guide_scene,panel.interface_language,panel.guide_started_at)
                if current_narration!=narration_key:
                    narration_key=current_narration
                    narrator.reserve()
                    narrator.start(*narration_key[:2])
                if narrator.pending is not None:
                    narrator.update(read_desktop().get('state')=='paused')
                if not narrator.active and narrator.owns_output:
                    narrator.release()
            else:
                if narrator.owns_output:
                    narrator.release()
                narration_key=None
            x,y,pressed = touch.read()
            dirty = panel.touch_sample((x-left)/scale,(y-top)/scale,pressed) or dirty
            maix_time.sleep_ms(22)
        if panel.action in MODE_EXIT and not closing and not app.need_exit():
            panel.page = 'starting'
            show_frame(panel.paint())
            deadline = monotonic()+0.35
            while monotonic() < deadline and touch.read()[2] and not app.need_exit():
                maix_time.sleep_ms(20)
    finally:
        narrator.release()
        signal.signal(signal.SIGTERM,previous_handler)
        PANEL_READY.unlink(missing_ok=True)
        panel.transfer.close()
        touch.close()
        lcd.close()
    return MODE_EXIT.get(panel.action,0) if not closing and not app.need_exit() else 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--font", default=FONT)
    parser.add_argument("--page", default="dashboard")
    parser.add_argument("--language", choices=LANGUAGES)
    parser.add_argument("--icon", type=Path)
    parser.add_argument("--note", default="")
    parser.add_argument("--resume-explore", action="store_true")
    args = parser.parse_args()
    if args.icon:
        icon(args.icon)
        return 0
    try:
        imported = {} if args.preview else imported_context(load_config())
    except (OSError,ValueError):
        imported = {}
    memory = None if args.preview else LifeMemory()
    first_run=guide_due()
    setup=not args.preview and not args.resume_explore and guide_due(marker=LANGUAGE_SETUP)
    panel = Panel(load_data(),imported,args.font,args.note,memory,first_run,choose_language=setup)
    if args.resume_explore:
        panel.page = 'explore'
    if args.preview:
        panel.page = args.page
        if args.language:
            panel.preferences['interface'] = args.language
            panel.data = translate_demo(panel.dashboard_data,args.language)
        panel.paint().save(args.preview)
        return 0
    return run_device(panel,animate_launch=not args.resume_explore)


if __name__ == "__main__":
    raise SystemExit(main())
