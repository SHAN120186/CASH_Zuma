// Drawings of the New Year look. Plain SVG strings built from numbers: no user data,
// no external addresses, no images. NewYear.vue puts them on the page.
// Lights, snow and fireworks move as whole layers (opacity and transform only),
// so the browser does not repaint the picture while it is on the screen.
const DAY_MS = 864e5;
const P = [[0,120],[60,100],[110,108],[170,62],[220,80],[280,40],[340,55],[400,10],[450,28],[500,4]]; // the points of the sign-in chart
const f1 = value => (+value).toFixed(1);
const dn = iso => Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10)) / DAY_MS;

// The Moon in its real phase over Tashkent at 20:00: full on 24 December 2026, thin crescent on 6 January 2027.
// Elongation after J. Meeus, "Astronomical Algorithms": the drawn part differs from the real one by 0.2 points at most.
function moon(day, r) {
  const T = (dn(day) + 2440588.125 - 2451545) / 36525, sin = degrees => Math.sin(degrees * Math.PI / 180);
  const elongation = 297.8502 + 445267.1114 * T, sun = 357.5291 + 35999.0503 * T, own = 134.9634 + 477198.8675 * T;
  const angle = elongation + 6.289 * sin(own) - 2.1 * sin(sun) + 1.274 * sin(2 * elongation - own) + .658 * sin(2 * elongation) + .214 * sin(2 * own) + .11 * sin(elongation);
  const share = ((angle / 360) % 1 + 1) % 1, c = Math.cos(2 * Math.PI * share), edge = (Math.abs(c) * r).toFixed(2), a = share >= .5 ? 0 : 1, b = c < 0 ? a : 1 - a;
  return `<path d="M0 ${-r}A${r} ${r} 0 0 ${a} 0 ${r}A${edge} ${r} 0 0 ${b} 0 ${-r}Z"/>`;
}

// Fir tree; big ones get shadows under the tiers.
function fir(cx,top,h,o={}){
 const A=[0,.09,.21,.35,.5,.65],B=[.2,.335,.485,.64,.795,.93],W=[.082,.142,.2,.255,.305,.348],id=o.id||'f',big=h>140;let defs='',s='';
 const edge=i=>{const y0=top+h*A[i],y1=top+h*B[i],w=h*W[i],d=y1-y0;return{y0,y1,w,d}};
 const shape=i=>{const{y0,y1,w,d}=edge(i),m=4+i,dr=h*.03;
  let p=`M${f1(cx)} ${f1(y0)}C${f1(cx-w*.14)} ${f1(y0+d*.4)} ${f1(cx-w*.5)} ${f1(y0+d*.8)} ${f1(cx-w)} ${f1(y1)}`;
  for(let k=0;k<m;k++){const x=q=>-w+2*w*q/m,y=q=>y1+dr*(1-(x(q)/w)**2);p+=`Q${f1(cx+x(k+.5))} ${f1(y(k+.5)+h*.03)} ${f1(cx+x(k+1))} ${f1(y(k+1))}`}
  return p+`C${f1(cx+w*.5)} ${f1(y0+d*.8)} ${f1(cx+w*.14)} ${f1(y0+d*.4)} ${f1(cx)} ${f1(y0)}Z`};
 defs+=`<linearGradient id="${id}g" gradientUnits="userSpaceOnUse" x1="${f1(cx-h*.33)}" x2="${f1(cx+h*.33)}" y1="0" y2="0"><stop stop-color="#0B3A3B"/><stop offset=".55" stop-color="#14594F"/><stop offset="1" stop-color="#2F8C74"/></linearGradient>`;
 s+=`<path d="M${f1(cx-h*.028)} ${f1(top+h*.9)}h${f1(h*.056)}v${f1(h*.1)}h${f1(-h*.056)}Z" fill="#3A2540"/>`;
 for(let i=5;i>=0;i--){const sh=shape(i),{y0,y1,w,d}=edge(i);
  s+=`<path d="${sh}" fill="url(#${id}g)"/>`;
  if(i>0&&big){defs+=`<clipPath id="${id}c${i}"><path d="${sh}"/></clipPath>`;s+=`<g clip-path="url(#${id}c${i})"><path d="${shape(i-1)}" transform="translate(${f1(-h*.008)} ${f1(h*.03)})" fill="#082C30" opacity=".55"/></g>`}
  const sw=f1(h*(big?.017:.03)),q=(sx,t)=>{const u=1-t,bx=3*u*u*t*.14+3*u*t*t*.5+t*t*t,by=3*u*u*t*.4+3*u*t*t*.8+t*t*t;return[f1(cx+sx*w*bx*.95),f1(y0+d*by-h*.004)]};
  const cap=(sx,a,b,th)=>{const n=9,up=[],lo=[];for(let j=0;j<=n;j++){const t=a+(b-a)*j/n,[x,y]=q(sx,t),v=Math.sin(Math.PI*Math.pow(j/n,1.5))*th*(1+.22*Math.sin(j*2.4+i));up.push([+x+sx*th*.16,+y-th*.18]);lo.unshift([+x-sx*v*.62,+y+v*.62])}
   const pt=[...up,...lo];return'M'+pt.map(v=>f1(v[0])+' '+f1(v[1])).join('L')+'Z'};
  if(i>0||!big)s+=`<path d="${cap(1,.5,.985,sw*1.55)}" fill="#F7FAFF" stroke="#F7FAFF" stroke-width="${f1(sw*.45)}" stroke-linejoin="round"/><path d="${cap(-1,.6,.985,sw*1.25)}" fill="#B9C6EC" stroke="#B9C6EC" stroke-width="${f1(sw*.4)}" stroke-linejoin="round"/>`;
 }
 const col=['#FFC857','#FF5D73','#5FE3F5','#FFF3D6'];let k=0;
 if(o.lights!==false)for(let i=1;i<6;i++){const{y0,y1,w,d}=edge(i),a=-w*.53,b=w*.53,yy=y0+d*.74,n=big?2+i:2;
  if(big)s+=`<path d="M${f1(cx+a)} ${f1(yy)}Q${f1(cx)} ${f1(yy+d*.42)} ${f1(cx+b)} ${f1(yy-d*.06)}" fill="none" stroke="#062528" stroke-width="1.2"/>`;
  for(let j=0;j<n;j++){const t=(j+.5)/n,u=1-t,x=u*u*(cx+a)+2*u*t*cx+t*t*(cx+b),y=u*u*yy+2*u*t*(yy+d*.42)+t*t*(yy-d*.06),c=col[k%4],r=h*(big?.0105:.026);
   s+=`<g class="ny-tw ny-t${k%5}"><circle cx="${f1(x)}" cy="${f1(y+r)}" r="${f1(r*3.6)}" fill="url(#nyL${k%4})"/><circle cx="${f1(x)}" cy="${f1(y+r)}" r="${f1(r)}" fill="${c}"/></g>`;k++}}
 if(o.star!==false)s+=star(cx,top,h*(big?.047:.09),1);
 return`<defs>${defs}</defs>${s}`;
}

// Eight-pointed star on the top of the tree.
function star(cx,cy,r,on){let p='';for(let i=0;i<16;i++){const a=Math.PI*i/8-Math.PI/2,q=i%2?r*.4:i%4?r*.7:r*1.12;p+=(i?'L':'M')+f1(cx+Math.cos(a)*q)+' '+f1(cy+Math.sin(a)*q)}
 return(on?`<circle class="ny-halo" cx="${f1(cx)}" cy="${f1(cy)}" r="${f1(r*3.4)}" fill="url(#nyGlow)"/>`:'')+`<path d="${p}Z" fill="${on?'#FFC857':'#A59CF0'}"/><circle cx="${f1(cx)}" cy="${f1(cy)}" r="${f1(r*.27)}" fill="${on?'#FFF6DC':'#CFC9FA'}"/>`}

// Tashkent: TV tower, Chorsu bazaar dome, madrasa portal, apartment blocks.
function tower(x,y,k,c){
 const g=(d,f)=>`<path d="${d}" fill="${f}"/>`;
 return`<g transform="translate(${x} ${y})scale(${k})">`+g('M-27 0L-22 0L-4 -56L-8 -56Z',c.b)+g('M27 0L22 0L4 -56L8 -56Z',c.l)+g('M-5 0L5 0L3.6 -58L-3.6 -58Z',c.b)+
  `<path d="M-4.6 -8L4.6 -16M4.6 -8L-4.6 -16M-4.3 -20L4.3 -28M4.3 -20L-4.3 -28M-4 -32L4 -40M4 -32L-4 -40" stroke="${c.l}" stroke-width=".9"/>`+
  g('M-11 -56H11L9 -51H-9Z',c.b)+g('M-13 -66Q0 -70 13 -66L11 -58H-11Z',c.b)+`<path d="M-9.5 -62.4H9.5" stroke="#FFC857" stroke-width="2" stroke-dasharray="2.4 1.5"/>`+g('M4 -68.2Q9 -67.6 13 -66L11 -58H6Z',c.l)+
  g('M-3.2 -68H3.2L1.9 -122H-1.9Z',c.b)+g('M1 -68H3.2L1.9 -122H.9Z',c.l)+g('M-5 -122H5L4 -118.6H-4Z',c.b)+g('M-1.2 -122H1.2L.4 -186H-.4Z',c.l)+
  `<circle cx="0" cy="-187" r="2" fill="#FF5D73"/><circle cx="0" cy="-123" r="1.6" fill="#FF5D73"/></g>`}
function chorsu(x,y,k){
 let ribs='',arch='';for(let i=-4;i<=4;i++)ribs+=`<path d="M0 -62Q${i*13} -56 ${i*15.4} -17" stroke="#9FE4F5" stroke-width="${i?1:1.2}" opacity=".5" fill="none"/>`;
 for(let i=0;i<4;i++){const yy=-52+i*10,w=[25,42,54,61][i];ribs+=`<path d="M${-w} ${yy+7}Q0 ${yy-2} ${w} ${yy+7}" stroke="#9FE4F5" stroke-width=".8" opacity=".38" fill="none"/>`}
 for(let i=-5;i<=5;i++)arch+=`<path d="M${i*12.4-3.6} 0V-7Q${i*12.4} -13 ${i*12.4+3.6} -7V0Z" fill="${i%3===0?'#FFE2A0':'#FFC857'}"/>`;
 return`<g transform="translate(${x} ${y})scale(${k})"><path d="M-70 0V-16H70V0Z" fill="#1A3E73"/><path d="M34 0V-16H70V0Z" fill="#28589A"/>${arch}<path d="M-72 -15H72V-19H-72Z" fill="#DCE5FA"/><path d="M-66 -19C-62 -46 -34 -64 0 -64S62 -46 66 -19Z" fill="url(#nyDome)"/>${ribs}<path d="M-30 -57.4C-20 -62.4 -9 -64 0 -64S34 -61 48 -47.6Q42 -50 38 -46.6Q32 -52 26 -47Q18 -54 11 -48.6Q3 -56 -5 -51Q-12 -57 -18 -53.4Q-25 -58.6 -30 -57.4Z" fill="#F4F7FF"/><path d="M-9 -64V-71H9V-64Z" fill="#1F6C94"/><path d="M-11 -71C-9 -79 -4 -82 0 -82S9 -79 11 -71Z" fill="#EAF1FF"/><path d="M0 -82V-89" stroke="#FFC857" stroke-width="1.4"/><circle cx="0" cy="-90" r="1.8" fill="#FFC857"/></g>`}
function madrasa(x,y,k){
 const win=(a)=>`<path d="M${a} 0V-13Q${a+6} -23 ${a+12} -13V0Z" fill="#FFC857"/><path d="M${a} 0V-13Q${a+6} -23 ${a+12} -13" fill="none" stroke="#1A1656" stroke-width="1.2"/>`;
 return`<g transform="translate(${x} ${y})scale(${k})"><path d="M-74 0V-34H74V0Z" fill="#2B2478"/><path d="M28 0V-34H74V0Z" fill="#3C339A"/><path d="M-76 -34H-28V-38H-76ZM28 -34H76V-38H28Z" fill="#E3E8FB"/>${[-68,-50,38,56].map(win).join('')}<path d="M-30 0V-74H30V0Z" fill="#342B8C"/><path d="M20 0V-74H30V0Z" fill="#5448C2"/><path d="M-24 0V-68H24V0Z" fill="#2B2478"/><path d="M-19 0V-34Q-17 -50 0 -62Q17 -50 19 -34V0Z" fill="url(#nyWarm)"/><path d="M-19 -34Q-17 -50 0 -62Q17 -50 19 -34" fill="none" stroke="#5FE3F5" stroke-width="1.6"/><path d="M-6 0V-16Q0 -25 6 -16V0Z" fill="#5A2A1E"/><path d="M-32 -74H32V-79Q16 -82 0 -78Q-16 -82 -32 -79Z" fill="#F4F7FF"/><path d="M-37 0V-80H-31V0ZM31 0V-80H37V0Z" fill="#2B2478"/><path d="M-38 -80Q-34 -90 -30 -80ZM30 -80Q34 -90 38 -80Z" fill="#2A86AE"/></g>`}
function block(x,y,w,h,c,seed){
 let o=`<path d="M${x} ${y}v${-h}h${w}v${h}Z" fill="${c[0]}"/><path d="M${x+w} ${y}v${-h}l7 -4v${h}Z" fill="${c[1]}"/><path d="M${x-1.5} ${y-h}l7 -4.6h${w+2}l-6 4.6Z" fill="#E3E8FB"/>`,q=seed;
 for(let r=0;r<Math.floor((h-6)/9);r++)for(let i=0;i<Math.floor((w-4)/8);i++){q=(q*73+41)%101;const on=q%5<2;o+=`<path d="M${x+4+i*8} ${y-h+6+r*9}h4v4.6h-4Z" fill="${on?(q%3?'#FFC857':'#FFE9B8'):c[2]}"/>`}
 return o}

// Mountains; the light comes from the right.
const far='M0 268C16 258 26 250 40 246C52 250 62 254 76 252C92 240 104 230 120 226C132 232 142 238 154 238C168 226 182 214 198 212C212 220 224 230 238 230C252 218 268 208 284 206C300 214 316 226 332 226C346 214 358 206 374 204C392 214 408 230 426 230C440 220 456 212 472 212C488 220 504 232 522 232C536 220 552 210 568 210C586 218 602 230 620 230C636 216 652 206 670 206C686 212 700 224 714 224C728 216 742 210 754 210V350H0Z';
const near='M-6 312C14 292 32 268 54 258C68 262 78 276 92 278C110 262 130 240 152 230C168 236 180 254 198 258C222 236 242 196 270 180C290 190 304 222 324 232C334 230 342 222 354 220C372 230 388 256 406 262C428 252 448 234 470 230C488 238 502 258 520 262C542 250 566 226 590 222C610 230 630 252 650 256C668 248 684 236 702 234C722 242 742 264 762 270V352H-6Z';
const lit=['M270 180C290 190 304 222 324 232C330 240 340 262 352 286C338 282 334 268 326 262C324 274 314 268 310 252C304 262 296 250 292 236C286 244 280 226 278 214C274 212 272 196 270 180Z','M152 230C168 236 180 254 198 258C204 266 210 280 220 296C206 292 202 280 194 274C188 284 180 270 176 260C170 266 164 254 160 246C156 246 154 238 152 230Z','M54 258C68 262 78 276 92 278C98 288 102 300 108 308C96 304 92 294 84 290C78 296 72 284 68 278C62 280 56 268 54 258Z','M354 220C372 230 388 256 406 262C412 272 418 286 426 298C412 294 408 282 398 278C392 286 384 272 380 262C374 266 366 250 362 242C358 242 356 230 354 220Z','M470 230C488 238 502 258 520 262C526 272 532 286 540 298C526 294 522 282 512 278C506 286 498 272 494 262C488 266 482 252 478 246C474 246 472 238 470 230Z','M590 222C610 230 630 252 650 256C656 266 662 282 670 296C656 292 652 280 642 274C636 282 628 268 622 258C616 264 606 248 600 240C594 240 592 232 590 222Z','M702 234C722 242 742 264 762 270V300C748 296 742 284 734 280C726 286 720 272 716 264C710 264 704 246 702 234Z'];
const defs=()=>`<defs>${['#FFC857','#FF5D73','#5FE3F5','#FFF3D6'].map((c,i)=>`<radialGradient id="nyL${i}"><stop stop-color="${c}" stop-opacity=".75"/><stop offset=".4" stop-color="${c}" stop-opacity=".26"/><stop offset="1" stop-color="${c}" stop-opacity="0"/></radialGradient>`).join('')}<radialGradient id="nyGlow"><stop stop-color="#FFDf94" stop-opacity=".85"/><stop offset=".35" stop-color="#FFC857" stop-opacity=".34"/><stop offset="1" stop-color="#FFC857" stop-opacity="0"/></radialGradient><linearGradient id="nyFar" x2="0" y2="1"><stop stop-color="#9B88F3"/><stop offset="1" stop-color="#C2A9FB"/></linearGradient><linearGradient id="nyNear" x2="0" y2="1"><stop stop-color="#7263DC"/><stop offset="1" stop-color="#6252CB"/></linearGradient><linearGradient id="nyLit" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="180" y2="306"><stop stop-color="#FFFFFF"/><stop offset="1" stop-color="#A99BF2"/></linearGradient><linearGradient id="nyDome"><stop stop-color="#175A82"/><stop offset=".6" stop-color="#2388B0"/><stop offset="1" stop-color="#5CC4E2"/></linearGradient><linearGradient id="nyWarm" x2="0" y2="1"><stop stop-color="#FF9A3D"/><stop offset="1" stop-color="#FFDf94"/></linearGradient><linearGradient id="nyBack" x2="0" y2="1"><stop stop-color="#C9D1F3"/><stop offset="1" stop-color="#A9B4E4"/></linearGradient></defs>`;

// Gifts and a plate of tangerines.
function gifts(x,y,k){
 const box=(a,b,w,h,c,d,r)=>`<path d="M${a} ${b}v${-h}h${w}v${h}Z" fill="${c}"/><path d="M${a+w} ${b}v${-h}l6 -4v${h}Z" fill="${d}"/><path d="M${a} ${b-h}l6 -4h${w}l-6 4Z" fill="#F4F7FF"/><path d="M${a+w*.42} ${b}v${-h}h${w*.16}v${h}Z" fill="${r}"/><path d="M${a+w*.5+3} ${b-h-3}q-9 -9 -11 -3t11 3q9 -9 12 -4t-12 4Z" fill="${r}"/>`;
 const m=(a,b)=>`<circle cx="${a}" cy="${b}" r="6.2" fill="#F47A1F"/><path d="M${a-1} ${b-5.8}A6.2 6.2 0 0 1 ${a+5.6} ${b+2.4}Q${a+4} ${b-3.4} ${a-1} ${b-5.8}Z" fill="#FFB45C"/><path d="M${a} ${b-5.6}q4 -4 7 -1.6q-3 3 -7 1.6Z" fill="#2F8C74"/>`;
 return`<g transform="translate(${x} ${y})scale(${k})"><path d="M-6 3Q40 -4 122 3Q60 11 -6 3Z" fill="#C3CDEE"/>${box(4,2,34,26,'#5B4DF2','#8478FF','#FFC857')}${box(30,4,24,17,'#E23D5B','#FF6F86','#F4F7FF')}<path d="M58 -5Q90 -13 122 -5Q112 7 90 7T58 -5Z" fill="#FFFFFF"/><path d="M58 -5Q90 4 122 -5Q112 7 90 7T58 -5Z" fill="#3D74E8"/><path d="M64 -2.4Q90 5 116 -2.4" fill="none" stroke="#FFFFFF" stroke-width="1.6" stroke-dasharray="3 2.6"/>${m(78,-7)}${m(90,-6)}${m(101,-7)}${m(84,-16)}${m(96,-16)}${m(90,-25)}</g>`}

// Garland along the sign-in chart: one lamp per day.
const wire=pts=>pts.map((p,i)=>i?`Q${f1((pts[i-1][0]+p[0])/2)} ${f1((pts[i-1][1]+p[1])/2+5.5)} ${f1(p[0])} ${f1(p[1])}`:`M${f1(p[0])} ${f1(p[1])}`).join('');
function bulb(x,y,k,on,now,cls=''){
 return`${on?`<circle class="ny-halo ${cls}" cx="${f1(x)}" cy="${f1(y+13*k)}" r="${f1((now?34:23)*k)}" fill="url(#nyGlow)"/>`:''}<g transform="translate(${f1(x)} ${f1(y)})scale(${k})"><path d="M-3 -1.5H3V5H-3Z" fill="${on?'#6A4A1C':'#4A41A6'}"/><path d="M-3 5C-8 9 -7.4 20 0 21.5C7.4 20 8 9 3 5Z" fill="${on?'#FFC857':'rgba(214,208,255,.34)'}" stroke="${on?'none':'#CFC8FF'}" stroke-width="1"/><path d="M2.4 8.5C5 11.5 4.6 15.5 3 17.5" stroke="${on?'#FFF6DC':'#EBE8FF'}" stroke-width="1.6" stroke-linecap="round" fill="none"/></g>`}
function chart(st,o){const pts=P.map(([x,y])=>[o.x+x*o.kx,o.y+y*o.ky]),names=['23','24','25','26','27','28','29','30','31','1'];
 let s=`<path d="${wire(pts)}" fill="none" stroke="#EBE8FF" stroke-width="${o.sw||2.2}" stroke-linecap="round" opacity=".9"/>`;
 pts.forEach((p,i)=>{if(i===9)return;const on=i<st.lamps,now=i===st.lamps-1&&st.phase!=='holiday';s+=bulb(p[0],p[1],o.k,on,now,`ny-tw ny-t${i%5}`);
  if(o.labels)s+=`<text x="${f1(p[0])}" y="${f1(p[1]+21.5*o.k+14)}" text-anchor="middle" font-size="12" font-weight="${now?800:600}" fill="${now?'#FFD98A':'#EBE8FF'}">${names[i]}</text>`});
 return s}

// Fireworks of 31 December and 1 January.
function fireworks(list){return list.map(([x,y,r,c],i)=>{let s='';for(let a=0;a<14;a++){const t=Math.PI*2*a/14,q=.34+.1*(a%2);s+=`<path d="M${f1(Math.cos(t)*r*q)} ${f1(Math.sin(t)*r*q)}L${f1(Math.cos(t)*r)} ${f1(Math.sin(t)*r)}" stroke="${c}" stroke-width="2" stroke-linecap="round"/><circle cx="${f1(Math.cos(t)*r*1.14)}" cy="${f1(Math.sin(t)*r*1.14)}" r="1.7" fill="${c}"/>`}
  return`<g transform="translate(${x} ${y})">${s}</g>`}).join('')}

// Splits a drawing into a still picture and up to three layers of lights.
let seq=0;
const uniq=v=>{const n='_'+(++seq);return v.replace(/id="([^"]+)"/g,(m,a)=>`id="${a}${n}"`).replace(/url\(#([^)]+)\)/g,(m,a)=>`url(#${a}${n})`)};
function layers(svg,fw){
 const open=svg.match(/<svg[^>]*>/)[0],df=svg.match(/<defs><radialGradient id="nyL0">.*?<\/defs>/s)[0],b=[[],[],[]];
 const re=/<g class="ny-tw ny-t(\d)">.*?<\/g>|<circle class="ny-(?:halo |tw )[^"]*?ny-t(\d)"[^>]*\/>|<circle class="ny-halo"[^>]*\/>/gs;
 const base=svg.replace(re,(m,a,c)=>{b[(+(a??c??0))%3].push(m);return m.replace(/^<(g|circle) class="[^"]*"/,'<$1 opacity=".5"')});
 const vb=open.match(/viewBox="([^"]+)"/)[1].split(' ').map(Number);
 return uniq(base)+b.map((v,i)=>v.length?uniq(open.replace('class="ny-ground"',`class="ny-ground ny-l${i}"`)+df+v.map(x=>x.replace(/^<(g|circle) class="[^"]*"/,'<$1')).join('')+'</svg>'):'').join('')+
  (fw||[]).map(([x,y,r,c],i)=>uniq(open.replace('class="ny-ground"',`class="ny-ground ny-fw ny-f${i}" style="transform-origin:${(x/vb[2]*100).toFixed(1)}% ${(y/vb[3]*100).toFixed(1)}%"`)+fireworks([[x,y,r,c]])+'</svg>')).join('')}

// Sign-in page, 754x460, pinned to the bottom of the panel.
function scene(st,o={}){
 const base={b:'#231D6E',l:'#5A4DD0'};
 return`<svg class="ny-ground" viewBox="0 0 754 460" preserveAspectRatio="xMidYMax slice" aria-hidden="true">${defs()}
  <path d="${far}" fill="url(#nyFar)"/><path d="${near}" fill="url(#nyNear)"/>${lit.map(d=>`<path d="${d}" fill="url(#nyLit)"/>`).join('')}
  ${block(18,340,34,44,['#2E2784','#4A3FB4','#231D6E'],7)}${block(338,342,40,56,['#2E2784','#4A3FB4','#231D6E'],23)}${block(474,342,46,66,['#2E2784','#4A3FB4','#231D6E'],51)}${block(708,342,40,50,['#2E2784','#4A3FB4','#231D6E'],12)}
  ${tower(418,344,1.04,base)}${madrasa(262,344,.86)}${chorsu(128,346,.98)}
  <path d="M0 340C80 330 150 336 230 342S420 350 520 340S690 330 754 338V460H0Z" fill="url(#nyBack)"/>
  <path d="M0 360C90 346 190 364 300 366S500 376 600 358S720 352 754 356V460H0Z" fill="#CDD6F3"/>
  ${fir(470,322,62,{id:'fs',star:false,lights:st.toys})}${fir(34,318,66,{id:'ft',star:false,lights:st.toys})}
  <path d="M0 384C120 368 230 392 360 394S600 402 754 378V460H0Z" fill="#DFE6F8"/>
  <path d="M0 412C140 398 260 420 420 416S660 424 754 408V460H0Z" fill="#EDF1FA"/>
  <path d="M520 404Q630 388 742 402Q640 418 520 404Z" fill="#C3CDEE"/>
  ${st.toys?chart(st,{x:60,y:40,kx:1.14,ky:1.15,k:.92,labels:o.labels!==false}):''}
  ${fir(630,44.6,356,{id:'fb',star:false,lights:st.toys})}${st.toys?star(630,44.6,17,st.lamps>=10):''}
  ${st.toys&&o.labels!==false?`<text x="630" y="22" text-anchor="middle" font-size="12" font-weight="800" fill="${st.phase==='holiday'?'#FFD98A':'#EBE8FF'}">${o.label||''}</text>`:''}
  ${st.toys?gifts(430,412,.98):''}
 </svg>`}

// Sign-in page on a phone, 390x210.
function sceneM(st, v = 210) {
  // v: how much of the 210 units the panel shows; the tree, the garland and the tower fit into it.
  const base = {b: '#231D6E', l: '#5A4DD0'}, top = 210 - v + 22, share = v / 210, m = Math.max(.52, .6 * share);
  const mountains = `translate(${f1(195 - 377 * m)} ${f1(164 - 350 * m)})scale(${m.toFixed(3)})`, blocks = ['#2E2784', '#4A3FB4', '#231D6E'];
  return `<svg class="ny-ground" viewBox="0 0 390 210" preserveAspectRatio="xMidYMax slice" aria-hidden="true">${defs()}
   <g transform="${mountains}"><path d="${far}" fill="url(#nyFar)"/><path d="${near}" fill="url(#nyNear)"/>${lit.map(d => `<path d="${d}" fill="url(#nyLit)"/>`).join('')}</g>
   ${tower(214, 163, (.6 * Math.min(1, v / 185)).toFixed(3), base)}<g transform="translate(-12 -44)scale(.6)">${block(306,344,40,50,blocks,23)}${block(436,344,46,62,blocks,51)}</g>${madrasa(134,163,.52)}${chorsu(56,164,.58)}
   <path d="M0 160C60 154 120 160 190 163S320 158 390 160V210H0Z" fill="url(#nyBack)"/>
   <path d="M0 172C60 164 140 176 220 176S340 170 390 170V210H0Z" fill="#CDD6F3"/>${fir(20,146,34,{id:'fm',star:false,lights:st.toys})}
   <path d="M0 186C80 178 170 190 250 189S350 186 390 182V210H0Z" fill="#DFE6F8"/><path d="M0 199C90 192 180 202 270 200S350 200 390 196V210H0Z" fill="#EDF1FA"/>
   <path d="M282 190Q330 184 380 190Q332 197 282 190Z" fill="#C3CDEE"/>
   ${st.toys ? chart(st, {x: 26, y: top - 4 * .52 * share, kx: .6, ky: .52 * share, k: .5, sw: 1.5}) : ''}${fir(326, top, 188 - top, {id: 'fb', star: false, lights: st.toys})}${st.toys ? star(326, top, 10, st.lamps >= 10) + gifts(222, 196, .54) : ''}</svg>`;
}

// Stars and the Moon.
function sky(st,o={}){let s='',q=17;for(let i=0;i<(o.n||46);i++){q=(q*97+53)%9973;const x=q%1000/10,y=(q*31%1000)/10*(o.d||.62),r=[.7,.9,1.2,1.6][q%4];s+=`<circle cx="${x}%" cy="${y.toFixed(1)}%" r="${r}" fill="${i%7===0?'#FFE9B8':'#FFFFFF'}" opacity="${[.45,.6,.8,.9][q%4]}"/>`}
 const r=o.r||30;return uniq(`<svg class="ny-sky" width="100%" height="100%" aria-hidden="true">${s}</svg><svg class="ny-moon" viewBox="${-r*2.6} ${-r*2.6} ${r*5.2} ${r*5.2}" aria-hidden="true"><defs><radialGradient id="nyMoon"><stop offset=".3" stop-color="#FFF3D0" stop-opacity=".34"/><stop offset="1" stop-color="#FFF3D0" stop-opacity="0"/></radialGradient></defs><circle r="${r*2.6}" fill="url(#nyMoon)"/><circle r="${r}" fill="#FFF6DC" opacity=".07"/><g transform="rotate(-24)" fill="#FFF6DC">${moon(st.day,r)}</g></svg>`)}

// Company choice: winter morning, 1440x356.
function morning(st,mobile){
 const base={b:'#231D6E',l:'#5A4DD0'};
 return uniq(`<svg class="ny-morning" viewBox="0 0 1440 356" preserveAspectRatio="${mobile?'xMaxYMax':'xMidYMax'} slice" aria-hidden="true">${defs()}<defs><linearGradient id="mF" x2="0" y2="1"><stop stop-color="#DCE2F7"/><stop offset="1" stop-color="#EDF1FA"/></linearGradient><linearGradient id="mN" x2="0" y2="1"><stop stop-color="#CBD3F1"/><stop offset="1" stop-color="#DEE5F8"/></linearGradient><linearGradient id="mL" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="180" y2="306"><stop stop-color="#FFFFFF"/><stop offset="1" stop-color="#EAEEFB"/></linearGradient></defs>
  <g transform="translate(0 -72)"><path d="${far}" fill="url(#mF)"/><path d="${far}" transform="translate(1506.5 0)scale(-1 1)" fill="url(#mF)"/>${[694,0].map(x=>`<g transform="translate(${x} 0)"><path d="${near}" fill="url(#mN)"/>${lit.map(d=>`<path d="${d}" fill="url(#mL)"/>`).join('')}</g>`).join('')}
  <g opacity=".5">${block(150,346,40,56,['#2E2784','#4A3FB4','#231D6E'],23)}${block(470,346,46,66,['#2E2784','#4A3FB4','#231D6E'],51)}${block(860,346,42,52,['#2E2784','#4A3FB4','#231D6E'],7)}${block(930,346,38,40,['#2E2784','#4A3FB4','#231D6E'],12)}${tower(566,346,1.12,base)}${madrasa(730,346,.9)}${chorsu(316,348,1.02)}</g></g>
  <path d="M0 268C160 256 320 270 520 276S900 266 1100 270S1340 262 1440 268V356H0Z" fill="#E1E7F8"/>
  ${fir(1090,232,74,{id:'m1',star:false,lights:st.toys})}${fir(1296,222,82,{id:'m2',star:false,lights:st.toys})}${fir(96,226,78,{id:'m3',star:false,lights:st.toys})}
  <path d="M0 296C200 280 420 302 700 300S1180 304 1440 290V356H0Z" fill="#F3F6FD"/><g transform="translate(0 ${mobile?-24:0})">${fir(1196,70,236,{id:'mb',star:false,lights:st.toys})}${st.toys?star(1196,70,13,1):''}</g>${mobile||!st.toys?'':gifts(1050,312,.8)}</svg>`)}

// Pale mountains behind the page title.
function pano(){return`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1440 200"><defs><linearGradient id="a" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="196" y2="330"><stop stop-color="#D6DEF6"/><stop offset="1" stop-color="#EDF1FA"/></linearGradient><linearGradient id="b" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="180" y2="330"><stop stop-color="#CCD5F3"/><stop offset="1" stop-color="#EDF1FA"/></linearGradient><linearGradient id="c" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="180" y2="300"><stop stop-color="#FFF"/><stop offset="1" stop-color="#EDF1FA"/></linearGradient></defs><g transform="translate(0 -152)"><path d="${far}" fill="url(#a)"/><path d="${far}" transform="translate(1506.5 0)scale(-1 1)" fill="url(#a)"/>${[694,0].map(x=>`<g transform="translate(${x} 0)"><path d="${near}" fill="url(#b)"/>${lit.map(d=>`<path d="${d}" fill="url(#c)"/>`).join('')}</g>`).join('')}</g></svg>`}

// Night at the bottom of the menu, 236x250.
function side(st){return`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 236 250">${defs()}<defs><linearGradient id="s" x2="0" y2="1"><stop stop-color="#0B1026" stop-opacity="0"/><stop offset="1" stop-color="#2A2370"/></linearGradient><linearGradient id="n" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="180" y2="330"><stop stop-color="#2C2674"/><stop offset="1" stop-color="#1C1A55"/></linearGradient><linearGradient id="l" gradientUnits="userSpaceOnUse" x1="0" x2="0" y1="180" y2="300"><stop stop-color="#8F86E6"/><stop offset="1" stop-color="#2C2674"/></linearGradient></defs><path d="M0 0H236V146H0Z" fill="url(#s)"/>${[[22,14,1],[64,40,.8],[104,10,1.1],[150,34,.8],[186,12,1],[212,46,.8],[40,66,.7],[128,62,.7]].map(v=>`<circle cx="${v[0]}" cy="${v[1]}" r="${v[2]}" fill="#FFF" opacity=".7"/>`).join('')}<g transform="translate(-64 -28)scale(.5)"><path d="${near}" fill="url(#n)"/>${lit.map(d=>`<path d="${d}" fill="url(#l)"/>`).join('')}</g><path d="M0 136C50 128 110 140 160 137S220 130 236 134V250H0Z" fill="#151A44"/><path d="M0 146C60 138 130 150 236 142V250H0Z" fill="#11163A"/>${fir(196,64,78,{id:'sf',star:false,lights:st.toys})}${st.toys?star(196,64,6,1):''}</svg>`}

// Garland under the top bar: a 248px tile in three layers.
function garland(){
 const c=['#F2A20C','#E8384F','#0E9FC0','#6C5DFC'],W=248,seg=124,sag=26,H=48,pts=[];
 for(let k=0;k<2;k++)for(const t of[.18,.5,.82])pts.push([k*seg+t*seg,2*(1-t)*t*sag]);pts.push([0,0],[W,0]);
 const wrap=b=>`<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${b}</svg>`,use=pts.slice(0,6);
 const col=[0,1,2,3,0,1],bulbs=use.map((p,i)=>`<g transform="translate(${f1(p[0])} ${f1(p[1])})scale(1.12)"><path d="M-1.8 -.6h3.6v3.2h-3.6Z" fill="#39406B"/><path d="M-2 2.4C-4.8 5 -4.4 11 0 12C4.4 11 4.8 5 2 2.4Z" fill="${c[col[i]]}"/><path d="M1.5 4.6C2.8 6.2 2.6 8.2 1.8 9.4" stroke="#FFF" stroke-opacity=".8" stroke-width="1.1" stroke-linecap="round" fill="none"/></g>`).join('');
 const glow=g=>use.map((p,i)=>i%2===g?`<radialGradient id="g${i}"><stop stop-color="${c[col[i]]}" stop-opacity=".5"/><stop offset="1" stop-color="${c[col[i]]}" stop-opacity="0"/></radialGradient><circle cx="${f1(p[0])}" cy="${f1(p[1]+7.6)}" r="13" fill="url(#g${i})"/>`:'').join('');
 return[wrap(`<path d="M0 .6Q62 ${sag} 124 .6Q186 ${sag} 248 .6" fill="none" stroke="#39406B" stroke-width="1.3"/>${bulbs}`),wrap(glow(0)),wrap(glow(1))]}

// Snow on the logo.
const cap=()=>`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 44 17"><path d="M3 12C0 9 3 5.4 6.6 5.6C9 1.6 14.6 1.4 17 3.6C20.4 .4 27 .4 29.6 3.4C33.6 1.8 37.6 3.4 38.4 6C42 6.2 43.6 10 41 12.4C39.4 14.4 36.8 13.2 35.6 11.6C34.4 15.4 30.6 15.6 29.4 11.4C27 13.4 23.6 13 22 11C20 13.6 16.4 13.4 15 11.4C13.8 16.6 9.4 16.4 8.8 11.8C7 13.8 4.4 13.8 3 12Z" fill="#FFF"/><path d="M3 12C4.4 13.8 7 13.8 8.8 11.8C9.4 16.4 13.8 16.6 15 11.4C16.4 13.4 20 13.6 22 11C23.6 13 27 13.4 29.4 11.4C30.6 15.6 34.4 15.4 35.6 11.6C36.8 13.2 39.4 14.4 41 12.4" fill="none" stroke="#B9C6EC" stroke-width="1"/></svg>`;

const firIcon='<svg class="ny-ico" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 1.6l4 5.2h-2.2l3.4 4.6h-2.4l3.8 5H3.4l3.8-5H4.8l3.4-4.6H6Z" fill="#3FB595"/><path d="M10 1.6l4 5.2h-2.2l3.4 4.6h-2.4l3.8 5H10Z" fill="#7BE0C3"/><path d="M9 16.4h2v2.2H9Z" fill="#B98A5E"/><circle cx="10" cy="2.4" r="1.7" fill="#FFC857"/></svg>';

const festiveNight = st => st.phase === 'eve' || st.phase === 'holiday';
const snow = '<div class="ny-snow"><i></i><i></i><i></i></div>';

// narrow: a phone; visible: the shown part of the 210 units, from the real size of the panel.
export function signInScene(st, {narrow = false, visible = 210, label = ''} = {}) {
  const up = 210 - visible;
  if (narrow) return sky(st, {n: 22, d: .6, r: 16}) + layers(sceneM(st, visible), festiveNight(st) ? [[128,34 + up,17,'#FFC857'],[196,20 + up,13,'#5FE3F5'],[242,46 + up * .8,11,'#FF7D90']] : []) + snow;
  return sky(st) + layers(scene(st, {label}), festiveNight(st) ? [[130,90,28,'#FFC857'],[252,76,24,'#5FE3F5'],[528,-18,28,'#FF7D90']] : []) + snow + '<div class="ny-veil"></div>';
}
export const morningScene = (st, narrow = false) => morning(st, narrow);
export const treeIcon = firIcon;

function flakes(count, size, radii, seed) {
  let q = seed, s = '';
  for (let i = 0; i < count; i++) {q = (q * 97 + 53) % 9973; s += `<circle cx="${q % size}" cy="${(q * 31) % size}" r="${radii[i % radii.length]}" fill="#fff"/>`}
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}">${s}</svg>`;
}
// Backgrounds as CSS variables: data: images are allowed by the site's Content-Security-Policy.
export function cssImages(st) {
  const [line, lightsA, lightsB] = garland(), uri = svg => `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
  return {
    '--ny-snow-far': uri(flakes(12, 220, [.9, 1.2], 11)), '--ny-snow-mid': uri(flakes(10, 300, [1.5, 1.9], 37)), '--ny-snow-near': uri(flakes(8, 420, [2.3, 3], 71)),
    '--ny-garland': uri(line), '--ny-garland-a': uri(lightsA), '--ny-garland-b': uri(lightsB),
    '--ny-cap': uri(cap()), '--ny-menu': uri(side(st)), '--ny-mountains': uri(pano()),
  };
}
