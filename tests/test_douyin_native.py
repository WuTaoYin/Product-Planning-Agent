"""Native-summary contracts use fake visible pages, never credentials/network."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
from mvp.pipeline import douyin_native as d

ID='7624519913835334897'
CHAPTERS='章节要点\n文创产品的设计与使用体验，讨论材质、用途、价格和创新。\n00:00 引言\n00:23 产品设计与价格，评价当前同质化问题。\n内容由AI生成'
SUMMARY='视频总结\n这是视频作者分享文创产品的购买与使用体验的视频，总结包含具体品类、价格、赠品、设计风格及使用场景，并提醒消费者核对最新信息。\n以上结果由问问AI及全网内容生成，请结合专业知识审阅判断。'


class Locator:
    def __init__(self,text='',visible=False,click=None):
        self.text,self.visible,self.callback=text,visible,click
        self.first=self
    def count(self): return int(self.visible)
    def is_visible(self): return self.visible
    def nth(self,index):return self
    def evaluate(self,js): return self.text
    def inner_text(self,**kwargs): return self.text
    def click(self,**kwargs):
        if self.callback:self.callback()


class Page:
    def __init__(self,chapters='',blocked=False,ai=False,frame=None,url=None):
        self.url=url or f'https://www.douyin.com/video/{ID}'
        self.chapters,self.blocked,self.ai,self.frames=chapters,blocked,ai,([frame] if frame else [])
        self.clicked=[];self.closed=False
    def locator(self,selector):return Locator(visible=self.blocked)
    def get_by_text(self,text,**kwargs):
        if text=='章节要点':return Locator(self.chapters,bool(self.chapters))
        return Locator(visible=self.blocked)
    def get_by_role(self,role,**kwargs):return Locator(visible=self.ai,click=lambda:self.clicked.append('AI抖音'))
    def wait_for_timeout(self,ms):pass
    def goto(self,url,**kwargs):self.url=url
    def close(self,**kwargs):self.closed=True


class Frame:
    def __init__(self,text=SUMMARY,video_id=ID):
        self.url=f'https://so-landing.douyin.com/search_ai_mobile/pc?aweme_id={video_id}'
        self.text=text;self.clicked=[]
    def locator(self,selector):return Locator(self.text,True)
    def get_by_text(self,text,**kwargs):return Locator(visible=True,click=lambda:self.clicked.append(text))


def run_page(monkeypatch,page):
    clock=iter(x/100 for x in range(1000))
    monkeypatch.setattr(d.time,'monotonic',lambda:next(clock))
    return d._read_page(page,ID,.06)


def test_chapters_have_native_origin_and_unverified_basis(monkeypatch):
    page=Page(chapters=CHAPTERS,ai=True,frame=Frame())
    result=run_page(monkeypatch,page)
    assert result['summary']==CHAPTERS
    assert result['summary_origin']=='douyin_native_ai_chapters'
    assert result['content_basis']=='platform_native_summary_basis_unverified'
    assert result['summary_source_url'].endswith(ID)
    assert not page.clicked


def test_hidden_duplicate_label_does_not_hide_visible_chapters(monkeypatch):
    page=Page(chapters=CHAPTERS)
    original=page.get_by_text
    class Duplicated:
        def count(self):return 2
        def nth(self,index):return Locator(CHAPTERS if index else '',bool(index))
    page.get_by_text=lambda text,**kwargs:Duplicated() if text=='章节要点' else original(text,**kwargs)
    assert run_page(monkeypatch,page)['summary']==CHAPTERS


def test_native_ai_tab_can_read_video_bound_summary(monkeypatch):
    page=Page(ai=True,frame=Frame())
    result=run_page(monkeypatch,page)
    assert result['summary']==SUMMARY
    assert result['summary_origin']=='douyin_native_ai_summary'
    assert '全网内容生成' in result['native_summary_disclaimer']
    assert page.clicked==['AI抖音']


@pytest.mark.parametrize('text',['这是简介，不是总结','字幕\n00:01 文创体验','视频总结\n你好，请问有什么可以帮你？',
    '视频总结\n这是视频作者讲文创的。\n未标明生成来源',CHAPTERS+'\n全部评论\n评论内容'])
def test_ordinary_text_cannot_open_content_gate(text):
    assert not d._summary_text(text)
    if '全部评论' in text:assert not d._accepted_chapters(text)


def test_no_control_preserves_metadata_only(monkeypatch):
    result=run_page(monkeypatch,Page())
    assert result['summary']=='' and result['content_basis']=='metadata_only'
    assert result['native_summary_status']=='normal_ui_not_available'


def test_generic_ai_frame_or_other_video_not_accepted(monkeypatch):
    page=Page(ai=True,frame=Frame(video_id='1234567890123456789'))
    assert run_page(monkeypatch,page)['summary']==''
    assert not page.frames[0].clicked


def test_challenge_stops_before_click(monkeypatch):
    page=Page(chapters=CHAPTERS,blocked=True,ai=True)
    result=run_page(monkeypatch,page)
    assert result['native_summary_status']=='action_required' and not result['summary']
    assert not page.clicked


def test_redirect_outside_video_stops(monkeypatch):
    result=run_page(monkeypatch,Page(url='https://www.douyin.com/aisearch'))
    assert result['native_summary_status']=='unexpected_navigation'


@pytest.mark.parametrize('video_id,port,timeout',[
    ('https://evil.example',9222,30),(ID,80,30),(ID,True,30),(ID,9222,100),(ID,9222,0)])
def test_invalid_inputs_do_not_connect(video_id,port,timeout):
    with pytest.raises(ValueError):d.read_douyin_native_summary(video_id,port,timeout)


def test_reader_closes_only_its_temporary_page(monkeypatch):
    import playwright.sync_api as api
    page=Page(chapters=CHAPTERS)
    original=Page(url='https://www.douyin.com/jingxuan')
    context=SimpleNamespace(pages=[original],new_page=lambda:page)
    browser=SimpleNamespace(contexts=[context]) # deliberately has no close()
    runtime=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a,**k:browser))
    class Runtime:
        def __enter__(self):return runtime
        def __exit__(self,*args):pass
    monkeypatch.setattr(api,'sync_playwright',Runtime)
    result=d.read_douyin_native_summary(ID)
    assert result['summary']==CHAPTERS
    assert page.closed and not original.closed


def test_reader_reuses_exact_video_page_without_navigation_or_close(monkeypatch):
    import playwright.sync_api as api
    original=Page(chapters=CHAPTERS)
    original.goto=lambda *args,**kwargs:pytest.fail('must not navigate an existing video page')
    context=SimpleNamespace(pages=[original],new_page=lambda:pytest.fail('must reuse exact video'))
    browser=SimpleNamespace(contexts=[context])
    runtime=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a,**k:browser))
    class Runtime:
        def __enter__(self):return runtime
        def __exit__(self,*args):pass
    monkeypatch.setattr(api,'sync_playwright',Runtime)
    result=d.read_douyin_native_summary(ID)
    assert result['summary']==CHAPTERS and result['native_summary_page_reused']
    assert not original.closed and not original.clicked


def test_timeout_returns_empty_bounded_status(monkeypatch):
    import playwright.sync_api as api
    class TimeoutError(Exception):pass
    class Runtime:
        def __enter__(self):raise TimeoutError('no raw session details')
        def __exit__(self,*args):pass
    monkeypatch.setattr(api,'sync_playwright',Runtime)
    result=d.read_douyin_native_summary(ID)
    assert result['native_summary_status']=='timeout' and result['summary']==''
    assert 'no raw session details' not in str(result)


def test_comment_gate_never_connects_before_native_content_and_relevance(monkeypatch):
    import playwright.sync_api as api
    monkeypatch.setattr(api,'sync_playwright',lambda:pytest.fail('content gate must precede browser connection'))
    for gate in ({},{'id':ID,'summary':'简介','summary_origin':'description','relevance':'relevant','relevance_model':'deepseek-chat'},
                 {'id':ID,'summary':CHAPTERS,'summary_origin':'douyin_native_ai_chapters','relevance':'pending_ai_screening'},
                 {'id':'1234567890123456789','summary':CHAPTERS,'summary_origin':'douyin_native_ai_chapters','relevance':'relevant','relevance_model':'deepseek-chat'}):
        assert d.read_douyin_comments(ID,content_gate=gate)['status']=='content_gate_blocked'


def test_comment_output_is_bounded_and_bound_to_parent(monkeypatch):
    page=Page()
    original=page.locator
    class Rows:
        def evaluate_all(self,script,limit):
            assert '.FduGc_lz' in script and 'querySelector' in script
            return [{'text':'贴纸容易破损','source_position':i+1,'native_comment_id':None,'likes':None,'published_at':None,
                     'privacy_redactions':[]} for i in range(8)]
    page.locator=lambda selector:Rows() if selector=='[data-e2e="comment-item"]' else original(selector)
    clock=iter(x/100 for x in range(1000))
    monkeypatch.setattr(d.time,'monotonic',lambda:next(clock))
    result=d._read_comments_page(page,ID,5,.06)
    assert result['status']=='success' and len(result['comments'])==5
    assert all(row['product_id']==ID and row['source_url'].endswith(ID) and row['likes'] is None for row in result['comments'])
    assert all('user_id' not in row and 'author' not in row for row in result['comments'])


def test_no_visible_comments_does_not_claim_video_has_none(monkeypatch):
    page=Page()
    original=page.locator
    class Rows:
        def evaluate_all(self,*args):return []
    page.locator=lambda selector:Rows() if selector=='[data-e2e="comment-item"]' else original(selector)
    clock=iter(x/100 for x in range(1000))
    monkeypatch.setattr(d.time,'monotonic',lambda:next(clock))
    result=d._read_comments_page(page,ID,5,.06)
    assert result['status']=='no_visible_comments'
    assert '不证明' in result['message']


def test_comments_stop_on_challenge_before_dom_read(monkeypatch):
    page=Page(blocked=True)
    clock=iter(x/100 for x in range(1000))
    monkeypatch.setattr(d.time,'monotonic',lambda:next(clock))
    result=d._read_comments_page(page,ID,5,.06)
    assert result['status']=='action_required' and result['comments']==[]


@pytest.mark.parametrize('message,reason', [
    ('Execution context was destroyed, private-session-value', 'navigation_interrupted'),
    ('Target page, context or browser has been closed, private-session-value', 'target_closed'),
    ('Other error private-session-value', 'reader_error'),
])
def test_comment_failures_expose_only_safe_diagnostics(monkeypatch, message, reason):
    import playwright.sync_api as api
    page=Page()
    context=SimpleNamespace(pages=[page])
    runtime=SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=lambda *a,**k:SimpleNamespace(contexts=[context])))
    class Runtime:
        def __enter__(self):return runtime
        def __exit__(self,*args):pass
    def fail(*args):raise RuntimeError(message)
    monkeypatch.setattr(api,'sync_playwright',Runtime)
    monkeypatch.setattr(d,'_read_comments_page',fail)
    gate={'id':ID,'summary':CHAPTERS,'summary_origin':'douyin_native_ai_chapters',
          'relevance':'relevant','relevance_model':'deepseek-chat'}
    result=d.read_douyin_comments(ID,content_gate=gate)
    assert result['status']=='failed' and result['error_stage']=='read_visible_comments'
    assert result['error_reason']==reason and result['error_type']=='RuntimeError'
    assert 'private-session-value' not in str(result) and not page.closed
