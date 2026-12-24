import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent,mount,settle,text} from './helpers/mountVue.js';

const card=await compileComponent(new URL('../src/requests/RequestCard.vue',import.meta.url));
const app=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./requests/RequestCard.vue':card});
const link='#requests?company=UZGERMED&request_id=814';
const user={id:17,username:'test',role:'director',permissions:['view','approve']};
const companies=[{id:2,code:'ZUMA',active:true},{id:5,code:'UZGERMED',active:true},
 {id:8,code:'PAUSED',active:false},{id:1,code:'UNASSIGNED',active:true}];
const boot={user,csrf:'synthetic',companies:companies.filter(c=>c.active).map(({id,code})=>({id,code})),
 today:'2026-12-19',accounts:[],categories:[],roles:{}};
const reply=(data,status=200)=>({ok:status===200,status,json:async()=>data});
const cardReads=calls=>calls.filter(c=>/^\/api\/requests\//.test(c.url));

async function fixture(t,{hash=link,session=true,bootstrap=()=>reply(boot),missing=false}={}){
 const keys=['window','history','location','document','fetch','Document','ShadowRoot','FormData'];
 const saved=keys.map(k=>[k,Object.getOwnPropertyDescriptor(globalThis,k)]);
 const calls=[];
 globalThis.window=new EventTarget();
 globalThis.location={hash};
 globalThis.history={replaceState(state,title,url){location.hash=url;}};
 globalThis.document={hidden:true,activeElement:null,addEventListener(){},removeEventListener(){}};
 globalThis.FormData=class{get(){return 'test';}};
 globalThis.fetch=async(url,options={})=>{
  const company=options.headers?.['X-Company-ID'];
  calls.push({url,company,method:options.method||'GET'});
  if(url==='/api/me'&&!session)return reply({detail:'Please sign in'},401);
  if(url==='/api/me'||url==='/api/login')return reply({user,csrf:'synthetic'});
  if(url==='/api/companies')return reply({user,companies,csrf:'synthetic'});
  if(url==='/api/bootstrap')return bootstrap(company);
  if(url.startsWith('/api/requests?'))return reply({items:[],total:0});
  if(url==='/api/requests/814'&&!missing)return reply({id:814,number:'CF-00033',status:'pending',amount:'10.00',
   currency:'USD',channel:'bank',date:boot.today,actions:['approve'],required_documents:[],history:[]});
  return reply({detail:'Запись не найдена.'},404);
 };
 const view=mount(app);
 t.after(()=>{
  view.unmount();
  for(const [key,descriptor] of saved)if(descriptor)Object.defineProperty(globalThis,key,descriptor);else delete globalThis[key];
 });
 await settle();
 const navigate=async hash=>{location.hash=hash;window.dispatchEvent(new Event('hashchange'));await settle();};
 return {...view,calls,navigate};
}

test('a restored session opens the exact card in its own company, independent of list filters',async t=>{
 const {state,container,calls}=await fixture(t);
 assert.equal(state.companyId,5);
 assert.equal(state.page,'requests');
 assert.deepEqual(state.rows,[]);
 assert.deepEqual(cardReads(calls),[{url:'/api/requests/814',company:'5',method:'GET'}]);
 assert.match(text(container),/CF-00033/);assert.match(text(container),/Подтвердить решение/);
 // The list behind the card is in the currency of the request: it is a dollar one, the site opens in UZS.
 assert.equal(state.currency,'USD');
 assert.match(calls.filter(c=>c.url.startsWith('/api/requests?')).at(-1).url,/currency=USD/);
 assert.ok(calls.every(c=>c.method==='GET'));
 assert.equal(location.hash,'#requests');
 state.cardId=null;state.chooseCompany();await settle();
 assert.equal(state.companyId,null);assert.equal(cardReads(calls).length,1);
});

test('the request survives login without fetching private data before authentication',async t=>{
 const {state,calls}=await fixture(t,{session:false});
 assert.deepEqual(calls.map(c=>c.url),['/api/me']);assert.equal(location.hash,link);
 await state.signIn({currentTarget:{}});await settle();
 assert.equal(state.cardId,814);assert.equal(state.companyId,5);
 assert.deepEqual(calls.filter(c=>c.method!=='GET').map(c=>c.url),['/api/login']);
});

test('the normal list link, invalid IDs and unavailable companies never select a fallback company',async t=>{
 const {state,calls,navigate}=await fixture(t,{hash:'#requests'});
 assert.equal(state.companyId,null);assert.equal(state.error,'');
 for(const params of ['request_id=814','company=UZGERMED','company=OTHER&request_id=814',
  'company=PAUSED&request_id=814','company=UNASSIGNED&request_id=814','company=ZUMA&company=UZGERMED&request_id=814',
  'company=ZUMA&request_id=814&request_id=9','company=ZUMA&request_id=0','company=ZUMA&request_id=1e3',
  'company=ZUMA&request_id=-5','company=ZUMA&request_id=9007199254740992']){
  await navigate('#requests?'+params);
  assert.equal(state.companyId,null,params);assert.equal(state.cardId,null,params);
  assert.match(state.error,/недоступна/);
 }
 assert.deepEqual(calls.map(c=>c.url),['/api/me','/api/companies']);
});

test('company bootstrap must confirm company identity and request access before reading the card',async t=>{
 const responses=[{...boot,user:{...user,sections:{requests:'hidden'}}},
  {...boot,user:{...user,permissions:[]}},{...boot,companies:[{id:5,code:'OTHER'}]}];
 let response;
 const {state,calls,navigate}=await fixture(t,{hash:'#requests',bootstrap:()=>reply(response)});
 for(response of responses){
  await navigate(link);assert.equal(state.cardId,null);assert.equal(state.companyReady,false);
  assert.match(state.error,/недоступна/);
 }
 assert.equal(calls.filter(c=>c.url==='/api/bootstrap').length,responses.length);
 assert.equal(cardReads(calls).length,0);
});

test('a new link in an existing tab respects ongoing work and resolves a URL-encoded company',async t=>{
 const {state,calls,navigate}=await fixture(t,{hash:'#requests'});
 await state.selectCompany(2);await settle();
 state.reportEditing=true;await navigate(link);
 assert.equal(state.companyId,2);assert.equal(state.reportEditing,true);assert.equal(state.cardId,null);
 state.reportEditing=false;await navigate(link.replace('UZGERMED','%55ZGERMED'));
 assert.equal(state.companyId,5);assert.equal(state.cardId,814);
 await navigate('#requests?company=ZUMA&request_id=3');
 assert.equal(state.companyId,5);assert.equal(state.cardId,814);assert.equal(cardReads(calls).length,1);
});

test('a later hash cancels a slow company selection before it can open the old card',async t=>{
 let finish;
 const {state,calls,navigate}=await fixture(t,{bootstrap:()=>new Promise(resolve=>{finish=resolve;})});
 await navigate('#home');finish(reply(boot));await settle();
 assert.equal(location.hash,'#home');assert.equal(state.cardId,null);assert.equal(cardReads(calls).length,0);
});

test('a deleted or inaccessible card displays the server error without any decision',async t=>{
 const {container,calls}=await fixture(t,{missing:true});
 assert.match(text(container),/Запись не найдена/);assert.doesNotMatch(text(container),/Подтвердить решение/);
 assert.ok(calls.every(c=>c.method==='GET'));
});
