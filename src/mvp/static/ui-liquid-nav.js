/* Continuous glass selection for the shared workbench navigation. */
(() => {
  'use strict';
  const PAD = 14;
  const EDGE_COLORS = {idle:[18,18,18],working:[37,99,235],completed:[20,83,45],error:[220,38,38]};
  // Read the same semantic tokens as the CSS fallback, including theme changes.
  const edgePalette = (nav, selectionState) => {
    const style=getComputedStyle(nav),rgb=style.getPropertyValue('--ui-nav-'+selectionState+'-rgb').trim().split(/[,\s]+/).map(Number);
    const channels=rgb.length===3&&rgb.every(Number.isFinite)?rgb:EDGE_COLORS[selectionState];
    const color=channels.map(value=>Math.max(0,Math.min(255,value))/255);
    const idleStrength=parseFloat(style.getPropertyValue('--ui-nav-idle-strength'));
    return {color,strength:selectionState==='idle'?(Number.isFinite(idleStrength)?Math.max(0,Math.min(1,idleStrength)):.9):1};
  };
  const VERT = 'attribute vec2 a;void main(){gl_Position=vec4(a,0.,1.);}';
  const FRAG = `precision highp float;
uniform vec2 uSize;uniform float uDpr;uniform float uTime;uniform vec4 uPill;
uniform vec3 uHead;uniform vec3 uTail;uniform float uCy;uniform vec4 uRip[6];
uniform vec3 uMouse;uniform float uAmbient;uniform vec3 uEdge;uniform float uStatus;
float sdBox(vec2 p,vec2 b,float r){vec2 q=abs(p)-b+r;return length(max(q,0.))+min(max(q.x,q.y),0.)-r;}
float sdGlass(vec2 p,vec3 B){p-=vec2(B.x,uCy);p.x=max(abs(p.x)-B.y,0.);return length(p)-B.z;}
float smin(float a,float b,float k){float h=clamp(.5+.5*(b-a)/k,0.,1.);return mix(b,a,h)-k*h*(1.-h);}
float water(vec2 p){float a=sdGlass(p,uHead),b=sdGlass(p,uTail);return mix(min(a,b),smin(a,b,8.),smoothstep(0.,10.,abs(uHead.x-uTail.x)));}
float pillD(vec2 p){vec2 h=uPill.zw*.5;return sdBox(p-uPill.xy-h,h,h.y);}
float lens(float d,float w){float t=clamp(-d/w,0.,1.);return sqrt(1.-(1.-t)*(1.-t));}
float wave(vec2 p){float w=0.;for(int i=0;i<6;i++){vec4 r=uRip[i];if(r.w>0.){float x=length(p-r.xy)-r.z*240.;w+=r.w*exp(-r.z*1.7)*sin(x*.3)*exp(-x*x/700.);}}vec2 m=p-uMouse.xy;w+=uMouse.z*3.6*exp(-dot(m,m)/1000.);w+=uAmbient*(sin(p.x*.05+uTime*1.2)*.45+sin(p.x*.13-uTime*.85+p.y*.2)*.25);return w;}
float H(vec2 p){float dp=pillD(p);return lens(water(p),11.)*7.5+wave(p)*smoothstep(0.,7.,-dp);}
float caus(vec2 p,float t){vec2 q=p;float c=0.;for(int i=0;i<3;i++){q+=vec2(sin(q.y*1.1+t),cos(q.x*1.3-t*.7))*.6;c+=1./(1.+16.*abs(sin(q.x)*sin(q.y)));}return c/3.;}
void main(){
  vec2 p=vec2(gl_FragCoord.x/uDpr,(uSize.y*uDpr-gl_FragCoord.y)/uDpr);
  float dp=pillD(p),dd=water(p),h0=H(p);
  vec3 n=normalize(vec3(h0-H(p+vec2(1.,0.)),h0-H(p+vec2(0.,1.)),1.));
  vec3 V=vec3(0.,0.,1.);
  float spec=pow(max(dot(reflect(-normalize(vec3(-.45,-.8,.85)),n),V),0.),70.);
  float spec2=pow(max(dot(reflect(-normalize(vec3(.6,.75,.7)),n),V),0.),22.)*.3;
  float fres=clamp((1.-n.z)*4.,0.,1.);
  vec3 irid=mix(vec3(.66,.72,.80),vec3(.94,.97,1.),pow(fres,.8));
  float pm=1.-smoothstep(-1.,1.,dp);
  float dm=(1.-smoothstep(-1.,1.,dd))*(1.-smoothstep(-2.,1.,dp));
  float sh=(1.-smoothstep(-9.,9.,water(p-vec2(0.,5.))))*(1.-dm)*pm*.075;
  float th=lens(dd,11.);
  float cs=caus((p+n.xy*th*18.)*.085,uTime*.9);
  float rim=dm*(1.-smoothstep(0.,8.,-dd));
  float cres=dm*smoothstep(.12,.55,dot(n.xy,normalize(vec2(.55,.85))))*smoothstep(0.,3.,-dd);
  float body=.5+.5*clamp(-n.y*3.,-1.,1.);
  // Match Yingjie's primary glass. The center contributes premultiplied color exactly once.
  float da=dm*(.018+.018*body);
  vec3 dc=mix(vec3(.86,.88,.91),vec3(.96),body*.35)*da;
  float la=rim*.24;vec3 lc=mix(mix(vec3(.62,.65,.69),irid,.96),uEdge,.78*uStatus);dc=lc*la+dc*(1.-la);da=la+da*(1.-la);
  la=clamp(cres*.64+smoothstep(.35,.75,cs)*.32*th*dm,0.,.55);dc=mix(mix(vec3(.98),irid,.96),uEdge,.32*uStatus)*la+dc*(1.-la);da=la+da*(1.-la);
  la=clamp(dm*(spec*.34+spec2*.18),0.,.18);dc=vec3(1.)*la+dc*(1.-la);da=la+da*(1.-la);
  la=dm*smoothstep(-2.,0.,dd)*.82;dc=mix(mix(vec3(1.),irid,.99),uEdge,.88*uStatus)*la+dc*(1.-la);da=la+da*(1.-la);
  vec3 c=dc+vec3(.12,.13,.15)*sh*(1.-da);
  float a=da+sh*(1.-da);
  float glow=exp(-max(dd,0.)/3.)*(1.-dm)*pm*.2*uStatus;
  c+=uEdge*glow*(1.-a);a+=glow*(1.-a);
  gl_FragColor=vec4(c,a);
}`;
  const compile = (gl, type, source) => { const shader=gl.createShader(type);if(!shader)return null;gl.shaderSource(shader,source);gl.compileShader(shader);if(!gl.getShaderParameter(shader,gl.COMPILE_STATUS)){gl.deleteShader(shader);return null;}return shader; };
  const ensureRefractionFilter = nav => {
    if (!document.getElementById('ui-liquid-refract')) {
      const ns = 'http://www.w3.org/2000/svg';
      const svg = document.createElementNS(ns, 'svg');
      svg.setAttribute('class', 'ui-liquid-defs');
      svg.setAttribute('width', '0');
      svg.setAttribute('height', '0');
      svg.setAttribute('aria-hidden', 'true');
      svg.setAttribute('focusable', 'false');
      const filter = document.createElementNS(ns, 'filter');
      filter.setAttribute('id', 'ui-liquid-refract');
      filter.setAttribute('x', '0');
      filter.setAttribute('y', '0');
      filter.setAttribute('width', '100%');
      filter.setAttribute('height', '100%');
      filter.setAttribute('color-interpolation-filters', 'sRGB');
      const turbulence = document.createElementNS(ns, 'feTurbulence');
      turbulence.setAttribute('type', 'fractalNoise');
      turbulence.setAttribute('baseFrequency', '0.006 0.02');
      turbulence.setAttribute('numOctaves', '2');
      turbulence.setAttribute('seed', '7');
      turbulence.setAttribute('result', 'noise');
      const blur = document.createElementNS(ns, 'feGaussianBlur');
      blur.setAttribute('in', 'noise');
      blur.setAttribute('stdDeviation', '2');
      blur.setAttribute('result', 'soft');
      const displacement = document.createElementNS(ns, 'feDisplacementMap');
      displacement.setAttribute('in', 'SourceGraphic');
      displacement.setAttribute('in2', 'soft');
      displacement.setAttribute('scale', '60');
      displacement.setAttribute('xChannelSelector', 'R');
      displacement.setAttribute('yChannelSelector', 'G');
      filter.append(turbulence, blur, displacement);
      svg.append(filter);
      nav.append(svg);
    }
    const supported = typeof CSS !== 'undefined' && (
      CSS.supports('backdrop-filter', 'url(#ui-liquid-refract)') ||
      CSS.supports('-webkit-backdrop-filter', 'url(#ui-liquid-refract)')
    );
    const glass = nav.querySelector('.ui-nav-glass');
    if (glass) glass.dataset.refract = supported ? 'on' : 'off';
    return supported;
  };
  window.__workbenchLiquidMount = (nav, fallback) => {
    ensureRefractionFilter(nav);
    const scrollTarget=nav.querySelector('.ui-primary-scroll')||nav;
    const idle=edgePalette(nav,'idle');
    const canvas=document.createElement('canvas');canvas.className='ui-liquid-water';canvas.setAttribute('aria-hidden','true');nav.insertBefore(canvas,nav.firstChild);
    const state={
      a:{x:0,v:0},b:{x:0,v:0},tailRelease:0,target:0,q:0,r:20,cy:0,width:0,height:0,
      scrollLeft:scrollTarget.scrollLeft,selected:null,ready:false,needsMeasure:false,
      selectionState:'idle',edgeColor:[...idle.color],edgeStrength:idle.strength,
      colorFrom:idle.color,strengthFrom:idle.strength,targetEdge:idle.color,targetStrength:idle.strength,
      colorElapsed:.42,colorMoving:false,moving:false,rips:[],mouse:{x:0,y:0,s:0,on:false},
      raf:0,last:0,time:0,frameCount:0,visible:!document.hidden,
      reduced:matchMedia('(prefers-reduced-motion: reduce)').matches,gl:null,program:null,buffer:null
    };
    const waterRips=new Float32Array(24);
    const gl=canvas.getContext('webgl',{alpha:true,antialias:false,premultipliedAlpha:true,preserveDrawingBuffer:false});
    let uniforms={};
    if(gl){
      const vs=compile(gl,gl.VERTEX_SHADER,VERT),fs=compile(gl,gl.FRAGMENT_SHADER,FRAG);
      const program=gl.createProgram();
      if(vs&&fs&&program){
        gl.attachShader(program,vs);
        gl.attachShader(program,fs);
        gl.linkProgram(program);
        if(gl.getProgramParameter(program,gl.LINK_STATUS)){
          state.gl=gl;
          state.program=program;
          gl.useProgram(program);
          state.buffer=gl.createBuffer();
          gl.bindBuffer(gl.ARRAY_BUFFER,state.buffer);
          gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
          const loc=gl.getAttribLocation(program,'a');
          gl.enableVertexAttribArray(loc);
          gl.vertexAttribPointer(loc,2,gl.FLOAT,false,0,0);
          for(const name of ['uSize','uDpr','uTime','uPill','uHead','uTail','uCy','uRip[0]',
            'uMouse','uAmbient','uEdge','uStatus']){
            uniforms[name]=gl.getUniformLocation(program,name);
          }
        }
      }
      if(vs)gl.deleteShader(vs);
      if(fs)gl.deleteShader(fs);
      if(program&&!state.gl)gl.deleteProgram(program);
    }
    const waterOn=!!state.gl;nav.dataset.water=waterOn?'on':'off';
    let fallbackStretch;
    const measureNow=()=>{
      const w=nav.offsetWidth,h=nav.offsetHeight;
      if(!w||!h)return;
      state.width=w;state.height=h;
      const ratio=Math.min(devicePixelRatio||1,2),cw=Math.round((w+PAD*2)*ratio),ch=Math.round((h+PAD*2)*ratio);
      if(canvas.width!==cw||canvas.height!==ch){canvas.width=cw;canvas.height=ch;canvas.style.width=(w+PAD*2)+'px';canvas.style.height=(h+PAD*2)+'px';}
      const active=nav.querySelector('[aria-current="page"]');
      if(!active){
        state.ready=false;
        state.selected=null;
        state.rips=[];
        state.gl?.clear(state.gl.COLOR_BUFFER_BIT);
        return;
      }
      const selectionState=Object.hasOwn(EDGE_COLORS,active.dataset.navState)?active.dataset.navState:'idle';
      const palette=edgePalette(nav,selectionState);
      if(state.selectionState!==selectionState||palette.color.some((value,index)=>Math.abs(value-state.targetEdge[index])>.001)||palette.strength!==state.targetStrength){
        state.colorFrom=[...state.edgeColor];state.strengthFrom=state.edgeStrength;
        state.selectionState=selectionState;state.targetEdge=palette.color;
        state.targetStrength=palette.strength;state.colorElapsed=0;state.colorMoving=true;
      }
      if(nav.dataset.selectionState!==state.selectionState)nav.dataset.selectionState=state.selectionState;
      const nr=nav.getBoundingClientRect(),ar=active.getBoundingClientRect();
      const target=ar.left-nr.left+ar.width/2+PAD,q=Math.max(0,ar.width/2-ar.height/2),r=ar.height/2;
      state.cy=ar.top-nr.top+r+PAD;state.q=q;state.r=r;
      const scrollDelta=scrollTarget.scrollLeft-state.scrollLeft;
      state.scrollLeft=scrollTarget.scrollLeft;
      if(!state.ready){
        state.a.x=state.b.x=target;state.a.v=state.b.v=0;
        state.ready=true;
      }else{
        state.a.x-=scrollDelta;state.b.x-=scrollDelta;state.target-=scrollDelta;
        if(Math.abs(target-state.target)>.5)state.moving=true;
        if(state.selected!==active&&Math.abs(target-state.target)>1&&!state.reduced){
          // On a reversal, the end nearest the new tab becomes the leading end.
          if(Math.abs(target-state.b.x)<Math.abs(target-state.a.x)) [state.a,state.b]=[state.b,state.a];
          state.tailRelease=performance.now()+35;
          if(!waterOn){
            fallbackStretch?.cancel();
            fallbackStretch=fallback?.animate?.([
              {scale:'1 1'},
              {scale:'1.25 .83',offset:.28},
              {scale:'.97 1.04',offset:.73},
              {scale:'1 1'}
            ],{duration:470,easing:'cubic-bezier(.22,.65,.36,1)'});
          }
        }
      }
      state.selected=active;
      state.target=target;
    };
    const draw=()=>{
      if(!state.gl||!state.ready)return;
      const g=state.gl,s=state;
      g.viewport(0,0,canvas.width,canvas.height);
      g.useProgram(s.program);
      g.uniform2f(uniforms.uSize,s.width+PAD*2,s.height+PAD*2);
      g.uniform1f(uniforms.uDpr,Math.min(devicePixelRatio||1,2));
      g.uniform1f(uniforms.uTime,s.time);
      g.uniform4f(uniforms.uPill,PAD,PAD,s.width,s.height);
      const stretch=Math.min(Math.abs(s.a.x-s.b.x)/(2*(s.q+s.r)||1),1);
      g.uniform3f(uniforms.uHead,s.a.x,s.q*(1-.25*stretch),s.r*(1-.30*stretch));
      g.uniform3f(uniforms.uTail,s.b.x,s.q*(1-.80*stretch),s.r*(1-.50*stretch));
      g.uniform1f(uniforms.uCy,s.cy);
      waterRips.fill(0);
      s.rips.slice(-6).forEach((ripple,index)=>{
        waterRips.set([ripple.x,ripple.y,ripple.age,ripple.amp],index*4);
      });
      g.uniform4fv(uniforms['uRip[0]'],waterRips);
      g.uniform3f(uniforms.uMouse,s.mouse.x,s.mouse.y,s.mouse.s);
      g.uniform1f(uniforms.uAmbient,s.reduced?0:1);
      g.uniform3fv(uniforms.uEdge,s.edgeColor);
      g.uniform1f(uniforms.uStatus,s.edgeStrength);
      g.clearColor(0,0,0,0);
      g.clear(g.COLOR_BUFFER_BIT);
      g.drawArrays(g.TRIANGLES,0,3);
      s.frameCount++;
    };
    const addRipple=(x,y,amp)=>{if(!state.reduced)state.rips.push({x,y,age:0,amp});};
    const tick=now=>{
      state.raf=0;
      if(!state.visible)return;
      if(state.needsMeasure){state.needsMeasure=false;measureNow();}
      if(!state.ready)return;
      const dt=Math.min((now-state.last)/1000||1/60,1/30);
      state.last=now;state.time+=dt;
      if(state.reduced){
        state.a.x=state.b.x=state.target;
        state.a.v=state.b.v=0;state.moving=false;
      }else if(state.moving){
        const head=state.a,tail=state.b;
        const left=PAD+state.r,right=PAD+state.width-state.r;
        // Scrolling can move the selected tab outside the visible rail.
        const clampToRail=point=>{
          if(state.target<left||state.target>right||point.x>=left&&point.x<=right)return;
          point.x=Math.max(left,Math.min(right,point.x));
          point.v*=-.25;
        };
        head.v+=(210*(state.target-head.x)-25*head.v)*dt;
        head.x+=head.v*dt;
        clampToRail(head);
        if(now>=state.tailRelease){
          tail.v+=(190*(head.x-tail.x)-24*tail.v)*dt;
          tail.x+=tail.v*dt;
        }
        // The two lobes must overlap for the full length of a tab switch.
        const stretchLimit=Math.min(44,(state.q+state.r)*.82);
        const separation=head.x-tail.x;
        if(Math.abs(separation)>stretchLimit){
          tail.x=head.x-Math.sign(separation)*stretchLimit;
          tail.v=head.v;
        }
        clampToRail(tail);
        const settled=Math.abs(state.target-head.x)<.5&&Math.abs(head.v)<4
          &&Math.abs(head.x-tail.x)<.5&&Math.abs(tail.v)<4;
        if(settled){
          state.moving=false;
          head.x=tail.x=state.target;head.v=tail.v=0;
          addRipple(state.target,state.cy,.7);
        }
      }
      state.rips.forEach(p=>p.age+=dt);
      state.rips=state.rips.filter(p=>p.age<2.4);
      const mouseTarget=state.mouse.on&&!state.reduced?1:0;
      state.mouse.s+=(mouseTarget-state.mouse.s)*Math.min(1,dt*7);
      if(state.reduced||Math.abs(mouseTarget-state.mouse.s)<.01)state.mouse.s=mouseTarget;
      if(state.colorMoving){
        state.colorElapsed=Math.min(.42,state.colorElapsed+dt);
        const t=state.reduced?1:state.colorElapsed/.42,e=t*t*(3-2*t);
        for(let i=0;i<3;i++)state.edgeColor[i]=state.colorFrom[i]+(state.targetEdge[i]-state.colorFrom[i])*e;
        state.edgeStrength=state.strengthFrom+(state.targetStrength-state.strengthFrom)*e;
        state.colorMoving=t<1;
      }
      draw();
      const workingGlass=waterOn&&state.selectionState==='working'&&!state.reduced;
      const busy=workingGlass||state.colorMoving||state.moving||state.rips.length>0||Math.abs(mouseTarget-state.mouse.s)>.001;
      if(busy)state.raf=requestAnimationFrame(tick);
    };
    const run=()=>{if(state.raf||!state.visible)return;state.last=performance.now();state.raf=requestAnimationFrame(tick);};
    // Attribute, resize and scroll observers share one layout read and paint.
    const measure=()=>{state.needsMeasure=true;run();};
    const pointer=event=>{if(event.pointerType==='touch')return;const rect=nav.getBoundingClientRect();state.mouse.x=event.clientX-rect.left+PAD;state.mouse.y=event.clientY-rect.top+PAD;state.mouse.on=true;run();};
    const leave=()=>{state.mouse.on=false;run();};
    nav.addEventListener('pointermove',pointer,{passive:true});nav.addEventListener('pointerleave',leave,{passive:true});nav.addEventListener('pointerdown',event=>{const rect=nav.getBoundingClientRect();addRipple(event.clientX-rect.left+PAD,event.clientY-rect.top+PAD,.8);run();},{passive:true});
    nav.addEventListener('click',()=>{const rect=nav.getBoundingClientRect();addRipple(state.target,state.cy,1.05);run();},{passive:true});
    const observer=new MutationObserver(measure);observer.observe(nav,{subtree:true,attributes:true,attributeFilter:['aria-current','data-nav-state']});observer.observe(document.documentElement,{attributes:true,attributeFilter:['data-ui-theme']});observer.observe(document.body,{attributes:true,attributeFilter:['class']});const resizeObserver=new ResizeObserver(measure);resizeObserver.observe(nav);nav.querySelectorAll('.ui-nav-link').forEach(item=>resizeObserver.observe(item));
    const onScroll=()=>measure(),onResize=()=>measure(),onVisibility=()=>{state.visible=!document.hidden;if(state.visible)measure();else{cancelAnimationFrame(state.raf);state.raf=0;}};scrollTarget.addEventListener('scroll',onScroll,{passive:true});addEventListener('resize',onResize,{passive:true});document.addEventListener('visibilitychange',onVisibility);const motion=matchMedia('(prefers-reduced-motion: reduce)'),onMotion=()=>{state.reduced=motion.matches;if(state.reduced){fallbackStretch?.cancel();state.rips=[];}measure();};motion.addEventListener('change',onMotion);measure();
    const snapshot=()=>Object.freeze({webgl:waterOn,selectionState:state.selectionState,edgeColor:[...state.edgeColor],edgeStrength:state.edgeStrength,colorMoving:state.colorMoving,frameCount:state.frameCount,moving:state.moving,split:false,droplets:0,ripples:state.rips.length,head:state.a.x,tail:state.b.x,target:state.target,width:state.width,height:state.height,reducedMotion:state.reduced,visible:state.visible,mouseStrength:state.mouse.s});window.__workbenchLiquidSnapshot=snapshot;
    return{snapshot,destroy(){cancelAnimationFrame(state.raf);fallbackStretch?.cancel();observer.disconnect();resizeObserver.disconnect();scrollTarget.removeEventListener('scroll',onScroll);removeEventListener('resize',onResize);document.removeEventListener('visibilitychange',onVisibility);motion.removeEventListener('change',onMotion);nav.removeEventListener('pointermove',pointer);nav.removeEventListener('pointerleave',leave);state.program&&state.gl.deleteProgram(state.program);state.buffer&&state.gl.deleteBuffer(state.buffer);canvas.remove();}};
  };
})();
