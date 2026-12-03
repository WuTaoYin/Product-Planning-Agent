"""Exercise the independent page controller offline with a small DOM and mock API."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import shutil
import subprocess

import pytest

PAGE = Path(__file__).resolve().parents[1] / "src/mvp/static/douyin_comments.html"


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = {}
        self.labels = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            assert values["id"] not in self.ids, "duplicate element id"
            self.ids[values["id"]] = (tag, values)
        if tag == "label":
            self.labels.append(values.get("for"))


def test_inputs_are_labelled_and_no_approval_checkbox_is_offered():
    parsed = PageParser()
    parsed.feed(PAGE.read_text(encoding="utf-8"))
    for key in ("videoUrl", "collectionLimit", "importFiles"):
        assert key in parsed.labels
    assert "disabled" in parsed.ids["collectButton"][1]
    assert "disabled" in parsed.ids["importButton"][1]
    assert not any(attrs.get("type") == "checkbox" for _, attrs in parsed.ids.values())


def test_controller_observable_api_and_dom_behaviour():
    node = shutil.which("node")
    if node is None:
        pytest.skip("The page-controller regression requires Node.js")
    completed = subprocess.run([node, "-e", NODE_TEST, str(PAGE)], capture_output=True,
                               text=True, encoding="utf-8", timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "page contracts passed" in completed.stdout


NODE_TEST = r'''
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const html=fs.readFileSync(process.argv[1],'utf8');
const source=html.match(/<script id="douyinCommentsScript">([\s\S]*?)<\/script>/)[1];
const context={module:{exports:{}},URL,console,Date,Number,Set,Promise};vm.createContext(context);vm.runInContext(source,context);
const ui=context.module.exports;
class Element{
 constructor(tag='div'){this.tagName=tag;this.children=[];this.dataset={};this.attrs={};this.value='';this.hidden=false;this.disabled=false;this.files=[];this.listeners={};this._text='';}
 set textContent(v){this._text=String(v);this.children=[];} get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
 set innerHTML(_){throw Error('unsafe dynamic HTML');} get innerHTML(){throw Error('unsafe dynamic HTML');}
 append(...nodes){this.children.push(...nodes);} replaceChildren(...nodes){this._text='';this.children=[...nodes];}
 setAttribute(k,v){this.attrs[k]=v;} addEventListener(k,fn){this.listeners[k]=fn;}
}
function setup(handler){const elements=new Map();for(const match of html.matchAll(/id="([^"]+)"/g))elements.set(match[1],new Element());const document={getElementById(id){assert.ok(elements.has(id),'unknown id '+id);return elements.get(id);},createElement(tag){return new Element(tag);}};
 class FormData{constructor(){this.items=[];}append(k,v){this.items.push([k,v]);}}
 const calls=[],timers=[];const fetch=async(path,options)=>{calls.push({path,options});return handler(path,options);};
 const app=ui.createApp({document,fetch,location:{origin:'http://localhost:8000'},FormData,setTimeout(fn,ms){timers.push({fn,ms});return timers.length;},clearTimeout(){}});
 return {app,elements,calls,timers};}
function ok(data){return {ok:true,json:async()=>data};}
function base(path){if(path.includes('/records?limit=10'))return ok({records:[]});if(path.endsWith('/capabilities'))return ok({collections:{enabled:true},imports:{enabled:true}});if(path.endsWith('/jobs'))return ok({jobs:[]});throw Error('unexpected '+path);}
const event={preventDefault(){}};
(async()=>{
 assert.equal(ui.officialUrl('https://www.douyin.com/video/123?token=secret'),'https://www.douyin.com/video/123');
 for(const value of ['javascript:alert(1)','https://v.douyin.com/a','https://evil.test/video/123','https://a@www.douyin.com/video/123'])assert.equal(ui.officialUrl(value),null);
 assert.equal(ui.safeDownload('/api/v1/douyin-comments/jobs/abc/files/records','http://localhost:8000'),'/api/v1/douyin-comments/jobs/abc/files/records');
 for(const value of ['https://evil.test/api/v1/douyin-comments/jobs/a/files/b','javascript:alert(1)','/api/v1/douyin-comments/jobs/a/files/b?file=C:/private','/api/v1/douyin-comments/jobs/a/files/%2e%2e'])assert.equal(ui.safeDownload(value,'http://localhost:8000'),null);
 // Initial read uses the three read-only endpoints and presents only actual sample counts.
 const first=setup(base);await first.app.start();assert.ok(first.elements.get('jobList').children.length);assert.equal(first.timers[0].ms,5000);assert.equal(first.elements.get('collectButton').disabled,false);first.app.stop();
 // Untrusted comment text stays text, unsupported sources/downloads stay unlinked.
 first.app.renderDetail({kind:'import',status:'completed',counts:{review_records:2,primary_records:1,reply_records:1},sources:[{url:'https://www.douyin.com/video/123'},{url:'https://evil.test/'}],downloads:[{label:'raw',href:'/api/v1/douyin-comments/jobs/a/files/raw'},{label:'bad',href:'javascript:alert(1)'}],preview:[{original_text:'<img src=x onerror=alert(1)>[陶瓷]😍\n@朋友',comment_level:1},{original_text:'回复',comment_level:2}]});
 assert.equal(first.elements.get('jobSources').children.length,1);assert.equal(first.elements.get('jobDownloads').children.length,1);assert.ok(first.elements.get('jobRecords').textContent.includes('<img src=x onerror=alert(1)>[陶瓷]😍\n@朋友'));assert.ok(first.elements.get('jobDescription').textContent.includes('待审核资料'));
 // Validation blocks invalid links locally without issuing a collection request.
 const validation=setup(base);await validation.app.refresh();validation.calls.length=0;validation.elements.get('videoUrl').value='https://evil.test/video/123';await validation.app.submitCollection(event);assert.equal(validation.calls.length,0);assert.ok(validation.elements.get('collectionFeedback').textContent.includes('完整链接'));
 // A double click creates exactly one request, with no user-supplied approval fields.
 let resolvePost;const gate=new Promise(resolve=>resolvePost=resolve);const submit=setup(async(path,options)=>{if(path.endsWith('/jobs/collect')){await gate;return ok({job_id:'job1',status:'queued'});}if(path.endsWith('/jobs/job1'))return ok({job_id:'job1',status:'queued'});return base(path);});
 await submit.app.refresh();submit.elements.get('videoUrl').value='https://www.douyin.com/video/123?x=1';submit.elements.get('collectionLimit').value='5';const a=submit.app.submitCollection(event),b=submit.app.submitCollection(event);assert.equal(submit.elements.get('collectButton').disabled,true);resolvePost();await Promise.all([a,b]);const posts=submit.calls.filter(c=>c.path.endsWith('/jobs/collect'));assert.equal(posts.length,1);assert.deepEqual(JSON.parse(posts[0].options.body),{url:'https://www.douyin.com/video/123',limit:5});
 // Missing audit describes software-managed preparation without asking for approval fields.
 const audit=setup(async(path,options)=>path.endsWith('/jobs/collect')?{ok:false,json:async()=>({error_code:'PARENT_REVIEW_REQUIRED',message:'需要先读取并审核发布内容'})}:base(path));await audit.app.refresh();audit.elements.get('videoUrl').value='https://www.douyin.com/video/123';audit.elements.get('collectionLimit').value='5';await audit.app.submitCollection(event);assert.ok(audit.elements.get('collectionFeedback').textContent.includes('软件会自动读取并审核发布内容'));
 // The actual backend stage/message stays visible during automatic preparation and review.
 first.app.renderDetail({kind:'collect',status:'running',stage:'prepare_parent',message:'正在读取作品可见内容并审核相关性。',record_count:0});assert.equal(first.elements.get('jobStage').textContent,'当前阶段：读取发布内容并审核相关性');assert.ok(first.elements.get('jobNotice').textContent.includes('读取作品可见内容'));
 first.app.renderDetail({kind:'collect',status:'reviewing',stage:'review_parent',message:'正在审核研究范围。'});assert.equal(first.elements.get('jobStatus').textContent,'正在审核相关性');assert.equal(first.elements.get('jobStage').textContent,'当前阶段：审核内容相关性');assert.ok(first.elements.get('jobNotice').textContent.includes('审核研究范围'));
 first.app.renderDetail({kind:'collect',status:'preparing',message:'正在打开官方作品页面。'});assert.equal(first.elements.get('jobStatus').textContent,'正在读取发布内容');assert.equal(first.elements.get('jobStage').textContent,'当前阶段：读取官方发布内容');
 first.app.renderDetail({kind:'collect',status:'blocked',stage:'prepare_parent',message:'发布内容未体现博物馆文创关联。',stop_reason:'out_of_scope'});assert.ok(first.elements.get('jobNotice').textContent.includes('未体现博物馆文创关联'));
 // Platform busy rejects only collection; imports remain independently available.
 const busy=setup(async(path,options)=>path.endsWith('/jobs/collect')?{ok:false,status:409,json:async()=>({error_code:'PLATFORM_BUSY',message:'busy'})}:path.endsWith('/jobs/import')?ok({id:'busy_import',kind:'import',status:'queued'}):path.endsWith('/jobs/busy_import')?ok({id:'busy_import',kind:'import',status:'queued'}):base(path));await busy.app.refresh();busy.elements.get('videoUrl').value='https://www.douyin.com/video/123';busy.elements.get('collectionLimit').value='5';await busy.app.submitCollection(event);assert.ok(busy.elements.get('collectionFeedback').textContent.includes('原始 JSON 导入仍可使用'));assert.equal(busy.elements.get('importButton').disabled,false);assert.equal(busy.calls.filter(c=>c.path.endsWith('/jobs/collect')).length,1);busy.elements.get('importFiles').files=[{name:'raw.json'}];await busy.app.submitImport(event);assert.equal(busy.calls.filter(c=>c.path.endsWith('/jobs/import')).length,1);assert.ok(busy.elements.get('importFeedback').textContent.includes('请在任务记录中审核资料'));
 // Imports use multipart files; review counts never update formal sample counters.
 const upload=setup(async(path,options)=>path.endsWith('/jobs/import')?ok({job_id:'imp1',status:'completed'}):path.endsWith('/jobs/imp1')?ok({job_id:'imp1',kind:'import',status:'completed',counts:{review_records:999}}):base(path));await upload.app.refresh();upload.elements.get('importFiles').files=[{name:'raw1.json'},{name:'raw2.JSON'}];await upload.app.submitImport(event);const call=upload.calls.find(c=>c.path.endsWith('/jobs/import'));assert.equal(call.options.body.items.length,2);assert.equal(call.options.body.items[0][0],'files');assert.equal(call.options.headers,undefined);
 // A connection failure retains prior counts, disables submission, and exposes stale state.
 let offline=false;const network=setup(async(path)=>{if(offline)throw Error('offline');return base(path);});await network.app.refresh();offline=true;await network.app.refresh();assert.equal(network.elements.get('collectButton').disabled,true);assert.ok(network.elements.get('globalNotice').textContent.includes('保留上次结果'));assert.ok(network.elements.get('connectionStatus').textContent.includes('连接不完整'));
 // Indeterminate POST is not retried and directs the user to inspect job state first.
 const uncertain=setup(async(path)=>{if(path.endsWith('/jobs/collect'))throw Error('offline');return base(path);});await uncertain.app.refresh();uncertain.elements.get('videoUrl').value='https://www.douyin.com/video/123';uncertain.elements.get('collectionLimit').value='5';await uncertain.app.submitCollection(event);assert.equal(uncertain.calls.filter(c=>c.path.endsWith('/jobs/collect')).length,1);assert.ok(uncertain.elements.get('collectionFeedback').textContent.includes('结果暂不确定'));assert.equal(uncertain.elements.get('collectButton').disabled,true);
 const malformed=setup(async(path)=>{if(path.endsWith('/jobs/collect'))return {ok:true,json:async()=>{throw Error('broken');}};return base(path);});await malformed.app.refresh();malformed.elements.get('videoUrl').value='https://www.douyin.com/video/123';malformed.elements.get('collectionLimit').value='5';await malformed.app.submitCollection(event);assert.ok(malformed.elements.get('collectionFeedback').textContent.includes('结果暂不确定'));assert.equal(malformed.calls.filter(c=>c.path.endsWith('/jobs/collect')).length,1);
 console.log('page contracts passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
