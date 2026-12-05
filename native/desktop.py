"""Desktop voice and family tasks. The panel keeps ownership of the display."""

from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
from secrets import token_urlsafe
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Condition, Event, Lock, Thread
from time import monotonic, sleep, time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from desk_media import needs_translation
from explore import HERE, STATE, build_config, load_config, load_data, temporary_config
from explore import language_change_ready
from guide_audio import GUIDE_AUDIO
from language import load_preferences, translate
from life_memory import start_memory_tools, tool_config
from personal_status import load_identity, load_status, save_value
from recent_context import RUNTIME
from video_runtime import prepare_harness
from wake_words import load_wake_words

PREF = STATE/'desktop-listen'
SETTINGS = STATE/'family-gateway.json'
FAMILY_DEMO = STATE/'desktop-family-demo'
UI = RUNTIME/'desktop.json'
COMMAND = RUNTIME/'desktop-command'
WAKE_READY = RUNTIME/'desktop-wake-ready'
WAKE_SOUND = WAKE_READY.with_name(WAKE_READY.name+'-sound')
WAKE_ARMED = RUNTIME/'desktop-wake-armed'
WAKE_TRIGGERED = RUNTIME/'desktop-wake-triggered'
WAKE_CAPTURE = RUNTIME/'desktop-wake-capture'
PANEL_READY = RUNTIME/'desktop-panel-ready'
GROUP_START = RUNTIME/'family-group-start'
VOICE_SCOPE = 'lifepanel-desktop-voice.scope'
FAMILY_NAMES = {'mom':'妈妈','dad':'爸爸'}
DEMO_GROUP = (
    (0,'mom',('activity','where','today','recent'), '我在家整理阳台的花盆，这两天想换几盆耐晒的，晚点再去买菜。'),
    (0,'dad',('activity','where','today','availability','recent'), '我在小区里散步，晚点回家做饭。这两天还在整理书房。'),
    (0,'owner',(), '周六找个时间视频怎么样？你们什么时候有空？'),
    (0,'mom',('saturday',), '我周六上午要买菜，下午三点以后有空，可以视频。'),
    (0,'dad',('saturday',), '我周六上午有空，下午约了人打球。晚上回来再给你们说一声。'),
    (6,'mom',('saturday',), '我周六下午三点以后都方便，那先留着晚上，等爸爸回来再定个时间。'),
    (13,'dad',('recent',), '我这两天在整理书房，翻到几张老照片。周六视频拿给你们看。'),
    (20,'owner',(), '好呀，正好想听你们讲讲照片是在哪儿拍的。'),
    (28,'mom',('activity','today','availability'), '我先把阳台这两盆摆好，晚点出门买菜。想聊的话现在可以聊几句。'),
    (36,'dad',('activity','where','today','availability'), '我走到小区花园了，再绕一圈就回家做饭。现在方便说话。'),
)


def read_desktop():
    try:
        return json.loads(UI.read_text(encoding='utf-8'))
    except (OSError,ValueError):
        return {'state':'off','enabled':False,'jobs':[],'paired':[]}


def request_desktop(command):
    RUNTIME.mkdir(mode=0o700,parents=True,exist_ok=True)
    temp = COMMAND.with_suffix('.new')
    temp.write_text(command,encoding='ascii')
    temp.replace(COMMAND)


def start_family_group():
    try:
        with GROUP_START.open('x',encoding='ascii') as marker:
            marker.write(str(monotonic()))
    except OSError:
        pass


def demo_group():
    try:
        elapsed=max(0,monotonic()-float(GROUP_START.read_text(encoding='ascii')))
    except (OSError,ValueError):
        elapsed=0
    return [entry for entry in DEMO_GROUP if entry[0]<=elapsed]


def demo_family_reply(role, question, language='zh'):
    messages=[entry for entry in demo_group() if entry[1]==role]
    question=question.casefold()
    for topic,phrases in (
        ('saturday',('周六','星期六','礼拜六','周末','视频','打电话','saturday','weekend','video call')),
        ('recent',('最近','这两天','近况','这几天','这阵子','lately','recent','these days')),
        ('where',('在哪','在什么地方','到哪','在家','where','at home')),
        ('availability',('现在有空','现在方便','方便聊','有空吗','能聊一会','available','free','time to talk')),
        ('today',('今天','晚点','今儿','today','later')),
        ('activity',('在做','在干','在忙','做什么','干什么','忙啥','忙什么','忙不忙','做啥','干啥',
                     'doing','up to','working on','busy')),
    ):
        if any(phrase in question for phrase in phrases):
            match=next((text for _,_,topics,text in reversed(messages) if topic in topics),None)
            if match:
                return translate(match,language)
            break
    return translate('我这边还没有这件事的记录。',language)


@dataclass
class FamilyQuestion:
    id: str
    role: str
    text: str
    language: str
    connection: int
    created: float
    members: dict = field(default_factory=dict)

    def reusable(self, role, text, language, connection, now):
        same_question = (self.role, self.text, self.language, self.connection) == (role, text, language, connection)
        return same_question and (now - self.created < 90 or
                                  any(job['state'] == 'pending' for job in self.members.values()))


class FamilyLink:
    def __init__(self):
        self.incoming = Queue(maxsize=6)
        self.lock = Lock()
        self.changed = Condition(self.lock)
        self.jobs = {}
        self.questions = {}
        self.connection = 0
        self.route = None
        self.paired = []
        self.demo = False
        self.backend = ''
        self.personal = False
        self.share_recent = False
        self.sample_family = False
        self.settings = None
        self.active = True
        self.thread = Thread(target=self.run,daemon=True)
        self.thread.start()

    def request(self, method, path, payload=None, timeout=2, *, settings):
        data = json.dumps(payload,ensure_ascii=False).encode() if payload is not None else None
        request = Request(settings['url']+path,data=data,method=method,headers={
            'Authorization':'Bearer '+settings['token'],'Content-Type':'application/json',
        })
        with urlopen(request,timeout=timeout) as response:
            return json.load(response)

    def refresh(self):
        if FAMILY_DEMO.exists() and not SETTINGS.exists():
            self.use_sample_roles(True)
            return
        fallback=False
        try:
            raw=json.loads(SETTINGS.read_text(encoding='utf-8'))
            if not isinstance(raw,dict):
                raise ValueError('invalid family bridge settings')
            fallback=raw.get('fallback_demo') is True and FAMILY_DEMO.exists()
            url=urlsplit(raw['url'])
            if url.scheme not in ('http','https') or not url.hostname or url.username or url.query or url.fragment:
                raise ValueError('invalid family bridge')
            if url.scheme=='http' and url.hostname not in ('127.0.0.1','localhost','::1'):
                raise ValueError('cleartext family bridge must use a loopback tunnel')
            settings={'url':raw['url'].rstrip('/'),'token':raw['token']}
            health=self.request('GET','/health',timeout=3.5,settings=settings)
            agents=health.get('agents',[])
            backend = 'openclaw' if health.get('backend') == 'openclaw' else 'bridge'
            paired = [agent for agent in FAMILY_NAMES if agent in agents]
            personal = backend == 'openclaw' and health.get('personal') is True
            self.set_connection(backend, paired, settings, personal,
                                personal and raw.get('share_recent') is True,
                                backend == 'openclaw' and raw.get('sample_family') is True)
        except (OSError,ValueError,KeyError,TypeError):
            self.use_sample_roles(fallback)

    def use_sample_roles(self, enabled):
        self.set_connection('demo' if enabled else '', list(FAMILY_NAMES) if enabled else [])

    def set_connection(self, backend, paired, settings=None, personal=False, share_recent=False, sample_family=False):
        with self.changed:
            route = (backend, tuple(paired))
            if route != self.route or settings != self.settings:
                # Enqueue and route changes share this lock. All queued IDs still belong to the old route.
                while True:
                    try:
                        self.incoming.get_nowait()
                    except Empty:
                        break
                for job in self.jobs.values():
                    if job['state'] == 'pending':
                        job.update(state='failed', reply='连接已更改，这次任务已停止。')
                self.changed.notify_all()
                self.settings = settings
                self.connection += 1
                self.route = route
            self.backend = backend
            self.demo = backend == 'demo'
            self.paired = paired
            self.personal = personal
            self.share_recent = share_recent
            self.sample_family = sample_family

    def submit(self, role, question, wait=0):
        if not isinstance(question,str) or not question.strip() or len(question)>200:
            return {'ok':False,'error':'请说清楚你想问家人什么。'}
        if not isinstance(role,str) or role not in (*FAMILY_NAMES,'parents'):
            return {'ok':False,'error':'请说清楚要问妈妈、爸爸还是父母两位。'}
        question=' '.join(question.split())
        roles=list(FAMILY_NAMES) if role=='parents' else [role]
        with self.changed:
            now = monotonic()
            language = load_preferences()['voice']
            group = next((item for item in reversed(self.questions.values())
                          if item.reusable(role, question, language, self.connection, now)), None)
            if group is None:
                group = FamilyQuestion(uuid4().hex, role, question, language, self.connection, now)
            accepted = group.members
            unavailable={}
            for member in roles:
                if member in accepted:
                    continue
                job,error=self.enqueue(member,question,group=group)
                if job is not None:
                    accepted[member]=job
                else:
                    unavailable[FAMILY_NAMES[member]]=error
            if accepted:
                # A repeated submission also becomes the latest question for follow-ups.
                self.questions.pop(group.id, None)
                self.questions[group.id] = group
            if wait and accepted:
                self.changed.wait_for(lambda:all(job['state']!='pending' for job in accepted.values()),timeout=wait)
            results={member:self.tool_result(job) for member,job in accepted.items()}
        if role!='parents':
            return results[role] if role in results else {'ok':False,'error':unavailable[FAMILY_NAMES[role]]}
        states={result['state'] for result in results.values()}
        state=next((value for value in ('pending','done','failed') if value in states),'unavailable')
        return {'ok':bool(results),'state':state,'members':results,'unavailable':unavailable,
                'request_id':group.id if results else None}

    def enqueue(self, role, question, context='', group=None):
        if role=='owner' and not self.personal:
            return None,'OpenClaw 个人助手暂不可用。'
        if role!='owner' and role not in self.paired:
            return None,FAMILY_NAMES[role]+'的 Agent 还没有连接。'
        now=monotonic()
        language = group.language if group else load_preferences()['voice']
        if group is None:
            for job in self.jobs.values():
                if (job['connection'] == self.connection and
                    (job['role'], job['question'], job.get('context', ''), job['language']) ==
                    (role, question, context, language) and (job['state'] == 'pending' or now-job['time'] < 90)):
                    return job, None
        if sum(job['state']=='pending' for job in self.jobs.values())>=6:
            return None,'还有家庭任务在等待，请稍后再试。'
        key=uuid4().hex
        job={'id':key,'role':role,'question':question,'state':'pending','time':now,'demo':self.demo,
             'announced':False,'language':language,'connection':self.connection}
        if group is not None:
            job.update(request_id=group.id, source=self.backend)
        if context:
            job['context']=context
        self.jobs[key]=job
        self.incoming.put_nowait(key)
        return job,None

    @staticmethod
    def spoken_reply(job):
        text=job['reply']
        if job['state']=='done' and job['role']!='owner':
            role=job['role']
            if not needs_translation(text,'en'):
                return translate(FAMILY_NAMES[role],'en')+' said: '+text
            if text.startswith('我'):
                text=('她' if role=='mom' else '他')+text[1:]
            return FAMILY_NAMES[role]+'说，'+text
        return text

    def tool_result(self, job):
        result={'ok':True,'job_id':job['id'],'state':job['state'],'question':job['question']}
        if 'request_id' in job:
            result.update(request_id=job['request_id'], source=job['source'])
        if job['state']!='pending':
            result['reply']=self.spoken_reply(job)
            job['announced']=True
        return result

    def latest(self, role=None, request_id=None):
        if role is not None and role not in (*FAMILY_NAMES, 'parents'):
            return {'ok':False,'error':'请选择妈妈、爸爸或父母两位。'}
        with self.lock:
            if request_id is not None:
                group = self.questions.get(request_id) if isinstance(request_id, str) else None
                if group is None:
                    return {'ok':False,'error':'找不到这次家庭代问。'}
            else:
                group = next((item for item in reversed(self.questions.values())
                              if role is None or role == item.role or role in item.members), None)
            if group is None:
                return {'ok':True,'members':{}}
            members = {member:self.tool_result(job) for member, job in group.members.items()
                       if role in (None, 'parents', member)}
            return {'ok':True,'request_id':group.id,'members':members}

    def ask_personal(self, question, recent, wait):
        if not isinstance(question,str) or not question.strip() or len(question)>200:
            return {'ok':False,'error':'请说清楚想请小龙虾处理的问题。'}
        with self.lock:
            share=self.share_recent
        context='\n'.join(note['text'] for note in recent.recent(limit=3))[:500] if share else ''
        with self.changed:
            job,error=self.enqueue('owner',' '.join(question.split()),context if self.share_recent else '')
            if job is None:
                return {'ok':False,'error':error}
            if wait:
                self.changed.wait_for(lambda:job['state']!='pending',timeout=wait)
            return self.tool_result(job)

    def personal_reply(self):
        with self.lock:
            job=next((job for job in reversed(self.jobs.values()) if job['role']=='owner'),None)
            return self.tool_result(job) if job else {'ok':True,'state':'empty'}

    def chat(self):
        with self.lock:
            demo=self.demo or self.sample_family
        messages=[{'speaker':FAMILY_NAMES.get(role,'我的小龙虾'),'text':text}
                  for _,role,_,text in demo_group()[-8:]] if demo else []
        return {'ok':True,'messages':messages}

    def pending_announcement(self):
        with self.lock:
            for job in self.jobs.values():
                if job['state']!='pending' and not job['announced']:
                    return job['id'],self.spoken_reply(job)
        return None

    def mark_announced(self, key):
        with self.lock:
            if key in self.jobs:
                self.jobs[key]['announced']=True

    def snapshot(self):
        with self.lock:
            jobs=[job for job in self.jobs.values() if job['role'] in FAMILY_NAMES][-6:]
            return ([{k:v for k,v in job.items() if k not in ('time','announced','connection')} for job in jobs],
                    list(self.paired),self.demo or self.sample_family)

    def run(self):
        pending={}
        next_health=0
        while self.active:
            now=monotonic()
            if now>=next_health:
                self.refresh()
                next_health=now+12
            try:
                key=self.incoming.get(timeout=.65)
                pending[key]=False
            except Empty:
                pass
            for key,accepted in list(pending.items()):
                with self.lock:
                    job=self.jobs[key].copy()
                    if job['state'] != 'pending':
                        pending.pop(key)
                        continue
                    settings = self.settings
                try:
                    elapsed=monotonic()-job['time']
                    if job['demo']:
                        if elapsed<1.3:
                            continue
                        response={'state':'done','reply':demo_family_reply(job['role'],job['question'],job['language'])}
                    elif elapsed>180:
                        response={'state':'failed','error':'暂时没收到'+FAMILY_NAMES.get(job['role'],'个人助手')+'的回复。'}
                    elif accepted:
                        response=self.request('GET','/jobs/'+key,settings=settings)
                    else:
                        payload={field:job[field] for field in ('id','role','question')}
                        if job.get('context'):
                            payload['context']=job['context']
                        response=self.request('POST','/jobs',payload,settings=settings)
                        pending[key]=True
                except HTTPError as error:
                    if error.code not in (400,403,404):
                        continue
                    response={'state':'failed','error':'家庭任务暂时无法送达。'}
                except (OSError,ValueError,KeyError):
                    continue
                if response.get('state') not in ('done','failed'):
                    continue
                key_text='reply' if response['state']=='done' else 'error'
                text=response.get(key_text)
                if not isinstance(text,str) or not text.strip():
                    text='家庭 Agent 暂时没有可播报的回复。'
                with self.changed:
                    if self.jobs[key]['state'] == 'pending':
                        self.jobs[key].update(state=response['state'],reply=text.strip()[:300])
                        self.changed.notify_all()
                pending.pop(key)
            with self.lock:
                cutoff=monotonic()-3600
                self.jobs={key:job for key,job in self.jobs.items() if job['time']>cutoff or key in pending}
                self.questions = {key:group for key, group in self.questions.items()
                                  if any(job['id'] in self.jobs for job in group.members.values())}


class DesktopAssistant:
    def __init__(self, memory, recent):
        self.memory,self.recent = memory,recent
        self.family = FamilyLink()
        self.requests = Queue(maxsize=2)
        self.running = Event()
        self.running.set()
        self.paused = Event()
        self.idle = Event()
        self.state = 'off'
        try:
            self.enabled=PREF.read_text(encoding='ascii').strip()!='off'
        except OSError:
            self.enabled=True
        self.last_ui = None
        self.caption = ''
        self.caption_at = 0
        self.caption_id = ''
        self.last_playback = None
        self.dialogue = False
        self.thread = Thread(target=self.run,daemon=True)
        self.thread.start()

    def publish(self, state, message=''):
        jobs,paired,demo=self.family.snapshot()
        visible=self.caption if monotonic()-self.caption_at<35 else ''
        value={'state':state,'message':message,'enabled':self.enabled,'jobs':jobs,'paired':paired,'family_demo':demo,
               'agent_backend':self.family.backend}
        value.update(caption=visible,caption_id=self.caption_id,playback=self.last_playback)
        if value!=self.last_ui:
            save_value(UI,value)
            self.last_ui=value
        self.state=state

    def command(self):
        try:
            value=COMMAND.read_text(encoding='ascii')
            COMMAND.unlink(missing_ok=True)
        except OSError:
            return ''
        if value in ('toggle','wake-on','wake-off'):
            self.enabled=not self.enabled if value=='toggle' else value=='wake-on'
            PREF.write_text('on' if self.enabled else 'off',encoding='ascii')
        return value

    def show_caption(self, text, key):
        text=' '.join(text.split())
        if not text:
            return
        self.caption,self.caption_id,self.caption_at=text[:600],key,monotonic()

    def pause(self):
        self.idle.clear()
        self.paused.set()
        return self.idle.wait(10)

    def resume(self):
        self.paused.clear()

    def close(self):
        self.running.clear()
        self.family.active=False
        self.thread.join(10)

    def camera_tool(self, payload):
        if not self.dialogue or not self.audio_running():
            return {'ok':False,'error':'当前桌面语音会话已结束。'}
        mode=payload.get('mode')
        if mode not in ('snapshot','explore'):
            raise ValueError('摄像头模式无效。')
        if mode=='snapshot':
            detail=payload.get('question','请用一句话描述镜头正前方的物品。')
            if not isinstance(detail,str) or not 1<=len(detail.strip())<=120:
                raise ValueError('请简短说明想看什么。')
        else:
            detail=''
        with suppress(Full):
            self.requests.put_nowait((mode,detail))
            return {'ok':True,'state':'accepted'}
        return {'ok':False,'error':'已有一个看图请求。'}

    def audio_running(self):
        return self.running.is_set() and not self.paused.is_set() and not GUIDE_AUDIO.exists()

    def disarm_wake(self,wake):
        WAKE_ARMED.unlink(missing_ok=True)
        deadline=monotonic()+.55
        while wake is not None and wake.poll() is None and WAKE_CAPTURE.exists() and monotonic()<deadline:
            sleep(.04)
        if WAKE_CAPTURE.exists():
            self.stop_child(wake)
            WAKE_CAPTURE.unlink(missing_ok=True)
            WAKE_READY.unlink(missing_ok=True)
            WAKE_SOUND.unlink(missing_ok=True)
            return None
        return wake

    def release_wake(self,wake):
        self.disarm_wake(wake)
        self.stop_child(wake)
        for marker in (WAKE_TRIGGERED,WAKE_CAPTURE,WAKE_READY,WAKE_SOUND):
            marker.unlink(missing_ok=True)

    def run(self):
        wake=None
        wake_started=0
        manual=False
        previous_words=None
        next_word_check=0
        for marker in (WAKE_ARMED,WAKE_TRIGGERED,WAKE_CAPTURE,WAKE_READY,WAKE_SOUND):
            marker.unlink(missing_ok=True)
        try:
            while self.running.is_set():
                command=self.command()
                if command=='talk':
                    manual=True
                elif command=='stop':
                    manual=False
                    WAKE_TRIGGERED.unlink(missing_ok=True)
                if self.paused.is_set():
                    if wake is not None:
                        self.release_wake(wake)
                        wake=None
                    manual=False
                    self.idle.set()
                    self.publish('paused')
                    sleep(.10)
                    continue
                self.idle.clear()
                if monotonic()>=next_word_check:
                    next_word_check=monotonic()+.75
                    words=load_wake_words()
                    if words!=previous_words:
                        previous_words=words
                        self.release_wake(wake)
                        wake=None
                if not self.enabled and wake is not None:
                    self.release_wake(wake)
                    wake=None
                if GUIDE_AUDIO.exists():
                    wake=self.disarm_wake(wake)
                    WAKE_TRIGGERED.unlink(missing_ok=True)
                    self.publish('paused')
                    sleep(.10)
                    continue
                if WAKE_TRIGGERED.exists():
                    WAKE_TRIGGERED.unlink(missing_ok=True)
                    manual=True
                if manual:
                    self.release_wake(wake)
                    wake=None
                    manual=False
                    self.voice()
                    continue
                announcement=self.family.pending_announcement()
                if announcement:
                    wake=self.disarm_wake(wake)
                    key,text=announcement
                    self.say(text)
                    if self.audio_running():
                        self.family.mark_announced(key)
                    continue
                try:
                    mode,question=self.requests.get_nowait()
                except Empty:
                    mode=''
                if mode:
                    self.release_wake(wake)
                    wake=None
                    if mode=='snapshot':
                        self.snapshot(question)
                    else:
                        self.voice('video')
                    continue
                if self.enabled and wake is None and PANEL_READY.exists():
                    wake=self.start_media('wake-monitor',str(WAKE_READY),str(WAKE_ARMED),
                                          str(WAKE_TRIGGERED),str(WAKE_CAPTURE))
                    wake_started=monotonic()
                if not self.enabled or not PANEL_READY.exists():
                    wake=self.disarm_wake(wake)
                    self.publish('off')
                elif wake is not None and wake.poll() is not None:
                    self.publish('error','唤醒暂不可用，点桌宠仍可说话')
                    if monotonic()-wake_started>4:
                        wake=self.disarm_wake(wake)
                        wake=None
                elif wake is not None:
                    WAKE_ARMED.touch(mode=0o600)
                    if WAKE_READY.exists():
                        sound=False
                        with suppress(OSError):
                            sound=time()-WAKE_SOUND.stat().st_mtime<.68
                        self.publish('wake_sound' if sound else 'waiting')
                    elif monotonic()-wake_started>18:
                        self.publish('error','唤醒暂不可用，点桌宠仍可说话')
                    else:
                        self.publish('starting','正在启动桌面唤醒')
                sleep(.12)
        finally:
            self.release_wake(wake)
            self.idle.set()
            self.publish('off')

    def start_media(self, action, *arguments):
        return subprocess.Popen([sys.executable,str(HERE/'desk_media.py'),action,*arguments],
                                stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,start_new_session=True)

    @staticmethod
    def stop_child(process):
        if process is not None and process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid,signal.SIGTERM)
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid,signal.SIGKILL)
                process.wait(timeout=1)

    def run_media(self, action, argument, timeout, *paths):
        process=subprocess.Popen([sys.executable,str(HERE/'desk_media.py'),action,argument,*map(str,paths)],
                                 stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE,start_new_session=True)
        deadline=monotonic()+timeout
        try:
            while self.audio_running() and monotonic()<deadline:
                try:
                    result,_=process.communicate(timeout=.25)
                    if process.returncode==0:
                        if action in ('describe','announce'):
                            for line in result.decode('utf-8',errors='replace').splitlines():
                                if line.startswith('LIFEPANEL_RESULT='):
                                    return line.removeprefix('LIFEPANEL_RESULT=')
                        return ''
                    return None
                except subprocess.TimeoutExpired:
                    continue
        finally:
            self.stop_child(process)
        return None

    def say(self, text, recorded=None):
        language=load_preferences()['voice']
        text=translate(text,language)
        key=uuid4().hex
        if not needs_translation(text,language):
            self.show_caption(text,key)
        self.last_playback='playing'
        self.publish('speaking')
        if recorded is None:
            with TemporaryDirectory(prefix='desk-announce-',dir=RUNTIME) as folder:
                recorded=Path(folder)/'reply.wav'
                localized=self.run_media('announce',text,24,recorded)
                if localized:
                    text=localized
                self.show_caption(text,key)
                playback=self.run_media('play',str(recorded),22) if localized else None
        else:
            self.show_caption(text,key)
            playback=self.run_media('play',str(recorded),22)
        self.last_playback='played' if playback is not None else 'unavailable'
        self.publish('speaking',text)

    def snapshot(self, question):
        with TemporaryDirectory(prefix='desk-look-',dir=RUNTIME) as folder:
            jpeg=Path(folder)/'frame.jpg'
            wav=Path(folder)/'reply.wav'
            self.publish('camera','正在开启摄像头')
            if self.run_media('capture',str(jpeg),7) is None:
                self.say('这次摄像头没取到画面。你可以再让我看一次。')
                return
            self.publish('recognizing','已取景，正在识别')
            answer=self.run_media('describe',question,22,jpeg,wav)
            if answer:
                self.say(answer,wav if wav.is_file() else None)
            else:
                self.say('已经拍到画面，但识别暂时没有返回。你可以再让我看一次。')

    def voice(self, mode='audio'):
        while self.audio_running() and self.voice_once(mode):
            pass

    def voice_once(self, mode):
        from playout import AudioRelay

        config_path=None
        relay=None
        server=None
        process=None
        failed=False
        reconnect=False
        try:
            self.publish('camera' if mode=='video' else 'connecting')
            secret=token_urlsafe(18)
            server=start_memory_tools(self.memory,secret,self.recent,self.family,desktop=self)
            base=load_config()
            voice_language=load_preferences()['voice']
            config=build_config(base,load_data(),self.memory.history(limit=4),
                tool_config(server.server_port,secret,desktop=True,personal=self.family.personal),mode=mode,
                personal_status=load_status(),personal_identity=load_identity(),recent_notes=self.recent.recent(limit=8),
                desktop=True,language=voice_language)
            relay=AudioRelay(base,mode)
            relay.start()
            relay.configure(config)
            config_path=temporary_config(config)
            self.dialogue=True
            with TemporaryDirectory(prefix='desk-harness-',dir=RUNTIME) as folder:
                prepare_harness(Path(folder),mode)
                command=['systemd-run','--scope','--quiet','--collect','--property=TimeoutStopSec=2s',
                         '--unit',VOICE_SCOPE,sys.executable,str(HERE/'video_runtime.py'),folder,'--headless']
                process=subprocess.Popen(command,env={**os.environ,'O5_HARNESS_CONFIG':str(config_path)},
                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
                try:
                    start=monotonic()
                    switch_at=None
                    language_at=None
                    next_language_check=0
                    caption_revision=0
                    last_caption_id=0
                    caption_key=uuid4().hex
                    while self.audio_running() and process.poll() is None:
                        now=monotonic()
                        command=self.command()
                        if command=='stop' or (command=='toggle' and not self.enabled):
                            break
                        if (not self.requests.empty() or self.family.pending_announcement()) and switch_at is None:
                            switch_at=now+1.2
                        if switch_at and now>=switch_at and (now-relay.last_speech>.75 or now>switch_at+6):
                            break
                        if now>=next_language_check:
                            next_language_check=now+.24
                            if load_preferences()['voice']!=voice_language:
                                language_at=now if language_at is None else language_at
                            else:
                                language_at=None
                        if language_at is not None and language_change_ready(language_at,now,relay.last_speech):
                            reconnect=True
                            break
                        if relay.session_ready.is_set():
                            if relay.caption_revision!=caption_revision:
                                caption_revision=relay.caption_revision
                                if last_caption_id!=relay.caption_id:
                                    caption_key=uuid4().hex
                                last_caption_id=relay.caption_id
                                self.show_caption(relay.caption,caption_key)
                            if now-relay.last_speech<.85:
                                self.publish('speaking')
                            elif now-relay.last_heard<1.55:
                                self.publish('hearing','听到你了')
                            elif mode=='video':
                                self.publish('camera','摄像头使用中')
                            else:
                                self.publish('listening','我在听')
                        if now-start>120 or (relay.session_ready.is_set() and now-max(start,relay.last_speech,relay.last_heard)>27):
                            break
                        if now-start>12 and not relay.session_ready.is_set():
                            failed=True
                            break
                        sleep(.13)
                    failed=failed or relay.failed or process.poll() not in (None,0)
                finally:
                    subprocess.run(['systemctl','stop',VOICE_SCOPE],
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5,check=False)
                    self.stop_child(process)
        except (OSError,ValueError,ImportError,subprocess.SubprocessError):
            failed=True
        finally:
            self.dialogue=False
            if relay is not None:
                relay.close()
            if server is not None:
                server.shutdown()
                server.server_close()
            if config_path is not None:
                config_path.unlink(missing_ok=True)
        if failed and self.audio_running():
            self.publish('error','语音连接未完成，可以再叫我一次')
            sleep(.8)
        return reconnect and not failed
