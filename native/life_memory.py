"""Local personal history and the loopback tools available to exploration."""

from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import sqlite3
from threading import Thread
from time import time

from explore import STATE
from language import LANGUAGES, VOICE_MODES, save_preference
from personal_status import save_status

BEIJING = timezone(timedelta(hours=8))
KINDS = {'meal', 'activity'}
STATES = {'planned', 'done'}


class LifeMemory:
    def __init__(self, path=None):
        self.path = path if path is not None else STATE / 'life.sqlite3'
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(descriptor)
        with closing(self.connect()) as database:
            database.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY,
                    kind TEXT NOT NULL CHECK(kind IN ('meal','activity')),
                    state TEXT NOT NULL CHECK(state IN ('planned','done')),
                    summary TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    event_time TEXT,
                    created REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_history ON events(event_date DESC, id DESC);
            ''')

    def connect(self):
        database = sqlite3.connect(self.path,timeout=4)
        database.row_factory = sqlite3.Row
        return database

    def record(self, payload):
        kind, state = payload.get('kind'), payload.get('state')
        if kind not in ('meal','activity') or state not in ('planned','done'):
            raise ValueError('请区分饮食与活动，以及计划与已完成。')
        text = payload.get('summary')
        if not isinstance(text,str):
            raise ValueError('记录需要一段描述。')
        summary = ' '.join(text.split())
        if not 1 <= len(summary) <= 160:
            raise ValueError('记录描述须在 1–160 字之间。')
        summary.encode('utf-8')
        now = datetime.now(BEIJING)
        day = payload.get('date') or now.date().isoformat()
        event_time = payload.get('time') or None
        if not isinstance(day,str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError('日期格式为 YYYY-MM-DD。')
        if event_time is not None:
            if not isinstance(event_time,str) or datetime.strptime(event_time,'%H:%M').strftime('%H:%M') != event_time:
                raise ValueError('时间格式为 HH:MM。')
        if state == 'done' and date.fromisoformat(day) > now.date():
            raise ValueError('未来的行动只能记为计划。')
        with closing(self.connect()) as database, database:
            database.execute('BEGIN IMMEDIATE')
            values = (kind,state,summary,day,event_time)
            recent = database.execute('''SELECT id FROM events WHERE kind=? AND state=? AND summary=?
                AND event_date=? AND event_time IS ? AND created>=? ORDER BY id DESC LIMIT 1''',
                                      (*values,time()-90)).fetchone()
            if recent:
                return {'ok':True, 'id':recent['id'], 'existing':True}
            added = database.execute('INSERT INTO events(kind,state,summary,event_date,event_time,created) VALUES(?,?,?,?,?,?)',
                                     (*values,time()))
            return {'ok':True, 'id':added.lastrowid, 'existing':False}

    def history(self, days=None, kind=None, limit=10, offset=0):
        query = 'SELECT id, kind, state, summary, event_date, event_time FROM events WHERE 1=1'
        params = []
        if days is not None:
            cutoff = datetime.now(BEIJING).date() - timedelta(days=days-1)
            query += ' AND event_date >= ?'
            params.append(cutoff.isoformat())
        if kind is not None:
            query += ' AND kind = ?'
            params.append(kind)
        query += ' ORDER BY event_date DESC, id DESC LIMIT ? OFFSET ?'
        with closing(self.connect()) as database:
            return [dict(row) for row in database.execute(query,(*params,limit,offset))]


class MemoryHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_args):
        pass

    def do_POST(self):
        path = '/' + self.server.secret
        action=self.path.removeprefix(path+'/')
        routes={'record','history','status','recent-remember','recent-read','family','family-reply','family-chat',
                'personal-agent','personal-reply','interface-language','voice-language'}
        if self.server.desktop is not None:
            routes.add('camera')
        if not self.path.startswith(path+'/') or action not in routes:
            self.send_error(404)
            return
        try:
            size = int(self.headers.get('Content-Length','0'))
            if not 0 < size <= 4096:
                raise ValueError('请求格式无效。')
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload,dict):
                raise ValueError('请求格式无效。')
            memory = self.server.memory
            if action in ('interface-language','voice-language'):
                setting='interface' if action=='interface-language' else 'voice'
                target=payload.get('language')
                if target not in (LANGUAGES if setting=='interface' else VOICE_MODES):
                    result={'ok':False,'error':'Choose a supported language.'}
                else:
                    preferences=save_preference(setting,target)
                    result={'ok':True,'interface':preferences['interface'],'voice':preferences['voice']}
            elif action=='family':
                wait=0 if self.server.desktop is not None else 4.5
                result=self.server.family.submit(payload.get('role'),payload.get('question'),wait=wait)
            elif action=='family-reply':
                result=self.server.family.latest(payload.get('role'), payload.get('request_id'))
            elif action=='family-chat':
                result=self.server.family.chat()
            elif action=='personal-agent':
                wait=0 if self.server.desktop is not None else 4.5
                result=self.server.family.ask_personal(payload.get('question'),self.server.recent_context,wait)
            elif action=='personal-reply':
                result=self.server.family.personal_reply()
            elif action=='camera':
                result=self.server.desktop.camera_tool(payload)
            elif action=='record':
                result = memory.record(payload)
            elif self.path.endswith('/status'):
                result = {'ok':True, 'status':save_status(payload.get('text'),'本人明确口述')}
            elif self.path.endswith('/recent-remember'):
                result = self.server.recent_context.remember([payload.get('note')])
            elif self.path.endswith('/recent-read'):
                recent=self.server.recent_context
                query=payload.get('query','')
                notes=recent.recent(query=query)
                result={'ok':True,'notes':notes or (recent.recent() if query else [])}
            else:
                days,kind = payload.get('days',14),payload.get('kind','all')
                if type(days) is not int or not 1 <= days <= 90 or kind not in ('all','meal','activity'):
                    raise ValueError('请选择有效的日期范围及类别。')
                result = {'ok':True,'records':memory.history(days,None if kind == 'all' else kind,limit=8)}
        except (ValueError,UnicodeError):
            result = {'ok':False,'error':'资料格式无效；请核对事件、日期及时间。'}
        except sqlite3.Error:
            result = {'ok':False,'error':'本机记忆暂不可用。'}
        except OSError:
            result = {'ok':False,'error':'本机暂时无法保存，请重试。'}
        body = json.dumps(result,ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def start_memory_tools(memory, secret, recent_context, family, desktop=None):
    server = ThreadingHTTPServer(('127.0.0.1',0),MemoryHandler)
    server.memory = memory
    server.secret = secret
    server.recent_context = recent_context
    server.family = family
    server.desktop = desktop
    Thread(target=server.serve_forever,daemon=True).start()
    return server


def tool_config(host, secret, desktop=False, personal=False):
    base = f'http://127.0.0.1:{host}/{secret}'
    def tool(name, path, description, properties, required):
        return {'name':name,'url':base+'/'+path,'description':description,
                'parameters':{'type':'object','properties':properties,'required':required},
                'foreground':True,'background':False,'timeoutSeconds':6,'maxResultChars':4000}
    result = [
        tool('set_interface_language','interface-language',
             'Switch the visible LifePanel interface when the user explicitly asks. '
             'Commands: 切换成英文、切换成中文、Switch to English、Switch to Chinese. '
             'Also accept “Exchange to English” and “Exchange to Chinese”. '
             'Use en for English menus or zh for Chinese menus. A different interface also sets the default spoken language. '
             'Do not call for a request to speak, translate, or explain in another language.',{
                 'language':{'type':'string','enum':list(LANGUAGES)},
             },['language']),
        tool('set_voice_language','voice-language',
             'Change spoken conversation language only when the user explicitly says “用英文跟我说话”, “请说中文”, '
             '“Speak English with me”, or “Speak Chinese”. Use en or zh. Use auto when asked to follow the menus. '
             'Do not use for translation requests or menu language commands.',{
                 'language':{'type':'string','enum':list(VOICE_MODES)},
             },['language']),
        tool('record_life_event','record','记下本人明确说过的饮食或活动。已发生用 done，已确定的意向用 planned。只写本人事实，不依据画面猜测。',{
            'kind':{'type':'string','enum':['meal','activity']},
            'state':{'type':'string','enum':['planned','done']},
            'summary':{'type':'string','maxLength':160,'description':'原意的简短描述，保留食物、动作或计划'},
            'date':{'type':'string','description':'本人明确说出的日期，按北京时间转成 YYYY-MM-DD；今天可省略'},
            'time':{'type':'string','description':'本人明确说出的时间 HH:MM，未知时省略'},
        },['kind','state','summary']),
        tool('get_life_history','history','读取最近本人记录，回答吃过什么、做过什么或结合历史提供建议。状态 planned 与 done 分开。',{
            'days':{'type':'integer','minimum':1,'maximum':90},
            'kind':{'type':'string','enum':['all','meal','activity']},
        },[]),
        tool('set_personal_status','status','仅在本人明确请你设置或更新状态时保存原意。不能从画面推断状态。',{
            'text':{'type':'string','maxLength':120},
        },['text']),
        tool('remember_recent_context','recent-remember','主动保存本人刚明确说的新事实、计划、偏好或限制，保留名称、时间和数量，一小时过期。本轮自己调用，不必等用户说“帮我记”。仅用本人说出的内容。',{
            'note':{'type':'string','maxLength':200},
        },['note']),
        tool('get_recent_context','recent-read','查询本机尚有效的一小时对话要点。回顾先用此工具。可省略关键词，以时间倒序读取。',{
            'query':{'type':'string','maxLength':80},
        },[]),
    ]
    roles={'type':'string','enum':['mom','dad','parents'],'description':'妈妈用 mom，爸爸用 dad，爸妈或父母用 parents。'}
    result += [
        tool('ask_family_agent','family','询问爸爸、妈妈或父母的活动、近况、位置、计划或是否有空时调用。直接问“我妈在做什么”“爸妈今天忙啥”也要查。按成员转述 reply，source 为 demo 时说明是本机示例，pending 表示仍在等待。',{
            'role':roles,
            'question':{'type':'string','maxLength':200,'description':'以“你”问每位家人，保留时间和主题，不附加个人资料。'},
        },['role','question']),
        tool('get_family_reply','family-reply','在用户问家人有没有回信、或者切换模式后追问之前的家庭答复时，有 request_id 时按编号查询。只指定 parents 时读取最近一次同时问爸妈的提问，省略参数时读取最近一次提问。', {
            'role':roles, 'request_id':{'type':'string','description':'ask_family_agent 返回的提问编号。'},
        },[]),
        tool('get_family_chat','family-chat','在用户问家庭群里刚才聊了什么、提到哪些安排时读取最近群消息。新问家人的近况用 ask_family_agent。',{},[]),
    ]
    if personal:
        result += [
            tool('ask_personal_agent','personal-agent','请 OpenClaw 小龙虾个人 Agent 处理明确交办的问题，例如定计划、梳理思路或给个结合近况的建议。直接转述 reply，pending 表示正在处理。',{
                'question':{'type':'string','maxLength':200,'description':'这一次用户实际想解决的问题。不要把档案、记忆或其他人的私聊加进问题。'},
            },['question']),
            tool('get_personal_agent_reply','personal-reply','读取刚才交给个人 Agent 的最新答复，不重复发起任务。',{},[]),
        ]
    if desktop:
        result.append(
            tool('use_desktop_camera','camera','用户让你看眼前的东西、辨认物品、颜色、文字或动作时，用 snapshot 取一张画面。要求持续用摄像头聊天时用 explore。结果随后播报。',{
                'mode':{'type':'string','enum':['snapshot','explore']},
                'question':{'type':'string','maxLength':120,'description':'本人明确要求镜头看什么。'},
            },['mode']))
    return result
