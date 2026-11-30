(function(){
var lang=document.body.dataset.lang||'en';var isqa=lang==='qa';
var q=document.getElementById('q'),sug=document.getElementById('sug'),timer=null,sel=-1,items=[],seq=0;
function hide(){sug.hidden=true;sel=-1}
function show(list){items=list;sug.innerHTML='';if(!list.length){hide();return}
 list.forEach(function(s,i){var li=document.createElement('li');li.textContent=s.title;
  if(s.to){var sm=document.createElement('small');sm.textContent='→ '+s.to;li.appendChild(sm)}
  li.onmousedown=function(e){e.preventDefault();go(s)};sug.appendChild(li)});
 sug.hidden=false;sel=-1}
function go(s){location.href='/'+lang+'/wiki/'+encodeURIComponent((s.to||s.title).replace(/ /g,'_')).replace(/%2F/g,'/').replace(/%3A/g,':')}
if(q&&!isqa){
 q.addEventListener('input',function(){clearTimeout(timer);var v=q.value.trim();if(!v){hide();return}
  timer=setTimeout(function(){var my=++seq;fetch('/api/suggest?lang='+lang+'&q='+encodeURIComponent(v)).then(function(r){return r.json()}).then(function(l){if(my===seq)show(l)}).catch(hide)},60)});
 q.addEventListener('keydown',function(e){var lis=sug.children;
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){if(sug.hidden||!lis.length)return;e.preventDefault();
   if(sel>=0)lis[sel].classList.remove('sel');sel=(sel+(e.key==='ArrowDown'?1:-1)+lis.length)%lis.length;lis[sel].classList.add('sel');q.value=items[sel].title}
  else if(e.key==='Enter'&&sel>=0){e.preventDefault();go(items[sel])}
  else if(e.key==='Escape')hide()});
 q.addEventListener('blur',function(){setTimeout(hide,120)});
 document.addEventListener('keydown',function(e){if(e.key==='/'&&document.activeElement.tagName!=='INPUT'){e.preventDefault();q.focus();q.select()}});
}
var tb=document.getElementById('theme');
if(tb)tb.onclick=function(){var cur=document.documentElement.getAttribute('data-theme');
 var dark=cur?cur==='dark':window.matchMedia('(prefers-color-scheme: dark)').matches;
 var nx=dark?'light':'dark';document.documentElement.setAttribute('data-theme',nx);try{localStorage.setItem('xp-theme',nx)}catch(e){}};
})();
