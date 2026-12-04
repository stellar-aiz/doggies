(function(){
 var d=document,i;
 d.body.classList.add('js');
 var links=d.querySelectorAll('a[data-view]');
 var navs=d.querySelectorAll('.sidenav a[data-view]');
 function top(){window.scrollTo(0,0);}
 function show(view,proc){
  var vs=d.querySelectorAll('.view');
  for(i=0;i<vs.length;i++){vs[i].classList.toggle('on',vs[i].id===view);}
  var ns=d.querySelectorAll('.pnode');
  for(i=0;i<ns.length;i++){
   ns[i].classList.toggle('focus',!!proc&&ns[i].getAttribute('data-proc')===proc);}
  for(i=0;i<navs.length;i++){
   var on=navs[i].getAttribute('data-view')===view;
   navs[i].classList.toggle('is-current',on);
   /* 現在地を含む details は開く。ただしリンクが summary 側（=大項目の見出し
      そのもの）にある場合、その details は開閉をクリック側に委ねる */
   if(on){var p=navs[i].parentNode,skip=!!p&&p.nodeName==='SUMMARY';
    while(p&&p.nodeName!=='NAV'){
     if(p.nodeName==='DETAILS'){if(skip){skip=false;}else{p.open=true;}}
     p=p.parentNode;}}
  }
  top();
  if(window.requestAnimationFrame){window.requestAnimationFrame(top);}
 }
 function pick(key){
  for(var j=0;j<links.length;j++){
   if(links[j].getAttribute('href')==='#'+key){return links[j];}}
  return null;
 }
 function apply(){
  var a=pick(location.hash.slice(1))||pick('s1');
  if(a){show(a.getAttribute('data-view'),a.getAttribute('data-proc'));}
 }
 for(i=0;i<links.length;i++){
  links[i].addEventListener('click',function(e){
   e.preventDefault();
   var s=this.parentNode;
   if(s&&s.nodeName==='SUMMARY'&&s.parentNode&&s.parentNode.nodeName==='DETAILS'){
    s.parentNode.open=!s.parentNode.open;}
   try{history.replaceState(null,'',this.getAttribute('href'));}catch(x){}
   show(this.getAttribute('data-view'),this.getAttribute('data-proc'));});
 }
 window.addEventListener('hashchange',apply);
 apply();
})();
