import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readyPostingSummary} from './helpers/bankPreview.js';
import {compileComponent,mount,settle,find,text,all} from './helpers/mountVue.js';
import {lang,setLang} from '../src/i18n/index.js';

const progressComponent=await compileComponent(new URL('../src/OperationProgress.vue',import.meta.url));
const periodComponent=await compileComponent(new URL('../src/PeriodFilter.vue',import.meta.url));
const moneyComponent=await compileComponent(new URL('../src/MoneyInput.vue',import.meta.url));
const appComponent=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./OperationProgress.vue':progressComponent,'./PeriodFilter.vue':periodComponent,'./MoneyInput.vue':moneyComponent});
const companyCard=await compileComponent(new URL('../src/CompanyCard.vue',import.meta.url));
const companyAvailability=await compileComponent(new URL('../src/admin/CompanyAvailability.vue',import.meta.url));
const companyPaused=await compileComponent(new URL('../src/CompanyPaused.vue',import.meta.url));
const reportEntryApp=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./CompanyCard.vue':companyCard,'./CompanyPaused.vue':companyPaused,'./admin/CompanyAvailability.vue':companyAvailability,'./OperationProgress.vue':progressComponent});
const idle={active:false,label:'',completed:0,total:0,error:''};
const user={id:1,username:'synthetic',name:'Synthetic',role:'director',permissions:['view','export','download']};
const company={id:2,code:'ZUMA',name:'Synthetic company'};
const deferred=()=>{let resolve;const promise=new Promise(done=>{resolve=done;});return {promise,resolve};};
const otherCompany={id:3,code:'UZGERMED',name:'Other synthetic company'};
const bootstrapBody=(selectedUser=user)=>({accounts:[],categories:[],counterparties:[],roles:{},companies:[company,otherCompany],today:'2026-10-10',user:selectedUser,csrf:'synthetic'});

test('admin logout then employee login never shows old company cards while employee choices are pending',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}),reportEntryApp);
 const adminOnly={id:44,code:'ADMIN_ONLY',name:'Previous admin private company',active:true};
 Object.assign(view.state,{user:{...user,role:'admin',holding_role:'admin'},companyReady:false,companyId:null,showCompanyControls:true,
  boot:{...bootstrapBody(),companies:[adminOnly,company],accounts:[{id:7,name:'Old private bank'}]},rows:[{id:9,note:'Old private operation'}],form:{note:'Old private note'},tgGroups:[{title:'Old private group'}]});await settle();
 assert.match(text(view.container),/Previous admin private company/);
 await view.state.logout();await settle();
 assert.deepEqual(view.state.boot.companies,[]);assert.deepEqual(view.state.boot.accounts,[]);assert.deepEqual(view.state.rows,[]);assert.deepEqual(view.state.form,{});assert.equal(view.state.tgGroups,null);assert.equal(view.state.showCompanyControls,false);
 const oldFormData=Object.getOwnPropertyDescriptor(globalThis,'FormData');
 globalThis.FormData=class{get(name){return name==='username'?'employee.synthetic':'Synthetic-Password-123!';}};
 t.after(()=>{if(oldFormData)Object.defineProperty(globalThis,'FormData',oldFormData);else delete globalThis.FormData;});
 const employee={...user,id:77,username:'employee.synthetic',role:'employee',holding_role:null,permissions:['request']};
 const choices=deferred(),priorFetch=globalThis.fetch;
 globalThis.fetch=async(url,options)=>url==='/api/login'?{ok:true,status:200,json:async()=>({user:employee,csrf:'employee-csrf'})}:url==='/api/companies'?choices.promise:priorFetch(url,options);
 const signingIn=view.state.signIn({currentTarget:{}});await settle();
 assert.equal(view.state.user.id,77);assert.equal(view.state.companyReady,false);assert.deepEqual(view.state.boot.companies,[]);
 assert.equal(all(view.container,n=>n.tag==='button'&&n.props.class==='company-card').length,0);
 assert.doesNotMatch(text(view.container),/Previous admin private company|Old private|Управление компаниями/);
 choices.resolve({ok:true,status:200,json:async()=>({user:employee,csrf:'employee-csrf',companies:[{...company,active:true}]})});await signingIn;await settle();
 assert.equal(all(view.container,n=>n.tag==='button'&&n.props.class==='company-card').length,1);
 assert.deepEqual(view.state.boot.companies.map(c=>c.id),[company.id]);assert.doesNotMatch(text(view.container),/Previous admin private company/);
});

test('a personal setting of another section never takes the decisions off the first screen',async t=>{
 // 23.12.2026: hiding «Бюджеты» from a director replaced «Ждут вашего решения» with a read-only panel.
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}));
 const rights=(sections,permissions=['view','approve','request_edit'])=>{
  view.state.user={...user,company_role:'director',permissions,sections};view.state.page='home';
  return ['approve','request_check','pay_bank','pay_cash'].filter(view.state.overviewHas);
 };
 assert.deepEqual(rights(null),['approve']);
 assert.deepEqual(rights({home:'view',budgets:'hidden',requests:'edit'}),['approve']);
 assert.deepEqual(rights({home:'view',requests:'edit',ledger:'edit'},['request_check','pay_bank','pay_cash']),['request_check','pay_bank','pay_cash']);
 // The server refuses decisions in a section that is hidden or only for looking, so nothing is offered there.
 for(const requests of ['view','hidden'])assert.deepEqual(rights({home:'view',requests}),[]);
 assert.equal(view.state.overviewHas('requests-view'),view.state.has('requests-view'));
 await settle();
});

test('a link from the overview opens the list in its currency, and the short home page hides a switch without effect',async t=>{
 const calls=[];
 const {view}=await fixture(t,async url=>{calls.push(url);return {ok:true,status:200,json:async()=>({items:[],total:0,pending_count:0,pending_amount:'0.00',forecast:[]})};});
 view.state.user={...user,company_role:'accountant',role:'accountant',permissions:['request','request_check','pay_bank','pay_cash','ledger','home_view']};
 view.state.boot={...view.state.boot,accounts:['UZS','USD'].map((currency,id)=>({id,currency,name:currency}))};
 view.state.page='home';await settle();
 assert.equal(view.state.showCurrency,false);
 await view.state.goWith('requests',{status:'pending',currency:'USD'});await settle();
 assert.equal(view.state.currency,'USD');assert.equal(view.state.showCurrency,true);
 assert.match(calls.filter(url=>url.startsWith('/api/requests?')).at(-1),/currency=USD/);
 // Paying is also posted to «Операции»: with that section only for looking the payments are not offered as one's own.
 view.state.user={...view.state.user,sections:{home:'view',requests:'edit',ledger:'view'}};
 assert.deepEqual(['request_check','pay_bank','pay_cash'].filter(view.state.overviewHas),['request_check']);
});

test('an overview left open is read again when the person returns to the tab and the site answers',async t=>{
 // 23.12.2026: a tab opened in the morning said «0 заявок ждут вашего решения» while the bot already counted new ones.
 let now=1_000_000_000,online=true;t.mock.method(Date,'now',()=>now);
 const {view,listeners}=await fixture(t,async url=>{
  if(url==='/build.json'){if(!online)throw TypeError('Failed to fetch');return {ok:true,status:200,json:async()=>({version:'synthetic'})};}
  return {ok:true,status:200,json:async()=>({items:[],total:0})};
 });
 view.state.page='home';await view.state.load();await settle();
 const loaded=()=>view.state.homeRefresh,back=async()=>{globalThis.document.hidden=false;listeners.get('visibilitychange:false')();await settle();};
 const opened=loaded();
 now+=60_000;await back();assert.equal(loaded(),opened); // a minute away: the numbers are fresh
 now+=30*60_000;globalThis.document.hidden=true;listeners.get('visibilitychange:false')();await settle();assert.equal(loaded(),opened);
 online=false;await back();assert.equal(loaded(),opened);assert.equal(view.state.error,''); // no network yet: the old numbers stay
 online=true;view.state.cardId=5;await view.state.checkRelease();await settle();assert.equal(loaded(),opened); // an open card is not disturbed
 view.state.cardId=null;await view.state.checkRelease();await settle();assert.equal(loaded(),opened+1);
 now+=30*60_000;await view.state.checkRelease();await settle();assert.equal(loaded(),opened+1); // not by the clock while it is being read
});

test('expired session clears company choices and private caches before another login',async t=>{
 const {view}=await fixture(t,async()=>({ok:false,status:401,json:async()=>({detail:'Synthetic session expired'})}),reportEntryApp);
 Object.assign(view.state,{boot:{...bootstrapBody(),accounts:[{id:7,name:'Expired private bank'}]},rows:[{id:3,note:'Expired private operation'}],showCompanyControls:true});await settle();
 await assert.rejects(view.state.api('/api/private-synthetic'),/Synthetic session expired/);await settle();
 assert.equal(view.state.user,null);assert.equal(view.state.csrf,'');assert.equal(view.state.companyId,null);assert.equal(view.state.companyReady,false);
 assert.deepEqual(view.state.boot.companies,[]);assert.deepEqual(view.state.boot.accounts,[]);assert.deepEqual(view.state.rows,[]);assert.equal(view.state.showCompanyControls,false);
 assert.doesNotMatch(text(view.container),/Expired private|Synthetic company|Other synthetic company/);
 assert.equal(view.state.error,'Synthetic session expired'); // the sign-in form says why it is there
});

test('late startup session restoration cannot clear a newer authenticated session',async t=>{
 const initial=deferred();const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}),reportEntryApp,initial.promise);
 view.state.endSession();
 const employee={...user,id:77,username:'new.employee',role:'employee',holding_role:null,permissions:['request']};
 Object.assign(view.state,{user:employee,csrf:'new-session-token',boot:{...bootstrapBody(employee),companies:[company]}});await settle();
 initial.resolve({ok:true,status:200,json:async()=>({user:{...user,role:'admin',holding_role:'admin'},csrf:'old-admin-token'})});await settle();
 assert.equal(view.state.user.id,77);assert.equal(view.state.csrf,'new-session-token');assert.deepEqual(view.state.boot.companies.map(c=>c.id),[company.id]);
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n)==='Управление компаниями'),undefined);
});

test('staff assigned only to a suspended company see a separate paused screen and can log out',async t=>{
 const calls=[];const {view}=await fixture(t,async(url)=>{calls.push(url);return {ok:true,status:200,json:async()=>[]};},reportEntryApp);
 Object.assign(view.state,{user:{...user,holding_role:null},companyReady:false,companyId:null,boot:{...bootstrapBody(),companies:[{...company,active:false}]}});await settle();
 const before=calls.length;await view.state.selectCompany(company.id);await settle();
 assert.equal(calls.length,before);assert.equal(view.state.companyId,null);assert.equal(view.state.companyReady,false);
 const paused=find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused'));assert.ok(paused);
 const heading=find(paused,n=>(n.tag==='h1'||n.tag==='h2')&&text(n)==='Работа компании временно приостановлена.');assert.ok(heading);
 assert.equal(find(paused,n=>n.tag==='main').props['aria-labelledby'],heading.props.id);
 assert.equal(heading.props.tabindex,'-1');assert.equal(globalThis.document.activeElement?.props?.id,heading.props.id);
 assert.match(text(paused),/Обратитесь к администратору\./);
 assert.equal(all(view.container,n=>n.tag==='button'&&String(n.props.class||'')==='company-card').length,0);
 assert.ok(find(paused,n=>n.tag==='button'&&text(n)==='Проверить доступ'));
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n)==='Управление компаниями'),undefined);
 await find(paused,n=>n.tag==='button'&&text(n)==='Выйти').props.onClick();await settle();assert.equal(view.state.user,null);
});

test('a stale company selection denied at bootstrap becomes disabled without getting financial data',async t=>{
 const calls=[];const {view}=await fixture(t,async url=>{calls.push(url);assert.equal(url,'/api/bootstrap');return {ok:false,status:403,json:async()=>({detail:'Компания отключена. Обратитесь к администратору.'})};},reportEntryApp);
 calls.length=0;Object.assign(view.state,{companyReady:false,companyId:null,boot:{...bootstrapBody(),companies:[{...company,active:true}]}});
 await view.state.selectCompany(company.id);await settle();
 assert.deepEqual(calls,['/api/bootstrap']);assert.equal(view.state.companyId,null);assert.equal(view.state.companyReady,false);assert.equal(view.state.busy,false);
 assert.equal(view.state.boot.companies[0].active,false);assert.deepEqual(view.state.boot.accounts,[]);
 assert.match(text(view.container),/Работа компании временно приостановлена\./);
});

test('a suspended active workspace clears private content and returns to the company list',async t=>{
 const {view}=await fixture(t,async()=>({ok:false,status:403,json:async()=>({detail:'Компания отключена. Обратитесь к администратору.'})}),reportEntryApp);
 Object.assign(view.state,{page:'ledger',rows:[{id:1,note:'Synthetic private content'}],boot:{...bootstrapBody(),companies:[company],accounts:[{id:7,name:'Private account',currency:'UZS'}]},user:{...user,permissions:['view','ledger']}});await settle();
 await assert.rejects(view.state.api('/api/ledger'),/Компания отключена/);await settle();
 assert.equal(view.state.companyReady,false);assert.equal(view.state.companyId,null);assert.deepEqual(view.state.rows,[]);assert.deepEqual(view.state.boot.accounts,[]);
 assert.doesNotMatch(text(view.container),/Synthetic private content|Private account/);
 assert.match(text(view.container),/Работа компании временно приостановлена\./);
});

test('holding users and ambiguous or partially available company lists retain the normal picker',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}),reportEntryApp);
 const inactive={...company,active:false},active={...otherCompany,active:true};
 for(const holding_role of ['admin','founder']){
  Object.assign(view.state,{user:{...user,role:holding_role,holding_role},companyReady:false,companyId:null,boot:{...bootstrapBody(),companies:[inactive]}});await settle();
  assert.equal(find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused')),undefined);
  assert.equal(all(view.container,n=>n.tag==='button'&&n.props.class==='company-card').length,1);
 }
 for(const companies of [[],[inactive,active],[inactive,{...otherCompany,active:false}]]){
  Object.assign(view.state,{user:{...user,role:'employee',holding_role:null},boot:{...bootstrapBody(),companies}});await settle();
  assert.equal(find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused')),undefined);
  assert.equal(all(view.container,n=>n.tag==='button'&&n.props.class==='company-card').length,companies.length);
 }
});

test('paused screen applies to every staff role regardless of stale broad permission flags',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}),reportEntryApp);
 for(const role of ['director','finance','accountant','cashier','employee','auditor','sales','procurement']){
  Object.assign(view.state,{user:{...user,role,holding_role:null,permissions:['view','ledger','users','write','import','download']},companyReady:false,companyId:null,
   boot:{...bootstrapBody(),companies:[{...company,active:false}],accounts:[],categories:[]}});await settle();
  assert.ok(find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused')),role);
  assert.equal(find(view.container,n=>n.tag==='button'&&text(n)==='Управление компаниями'),undefined);
  assert.equal(all(view.container,n=>n.tag==='button'&&n.props.class==='company-card').length,0);
 }
});

test('paused staff can only recheck their available company list and return to the picker after restoration',async t=>{
 const {view}=await fixture(t,async()=>{throw new Error('No financial requests expected');},reportEntryApp);
 const employee={...user,role:'employee',holding_role:null,permissions:['request']};
 Object.assign(view.state,{user:employee,companyReady:false,companyId:null,boot:{...bootstrapBody(employee),companies:[{...company,active:false}]}});await settle();
 const checked=deferred(),calls=[],priorFetch=globalThis.fetch;
 globalThis.fetch=async(url,options={})=>{calls.push([url,options]);assert.equal(url,'/api/companies');return checked.promise;};
 const button=find(view.container,n=>n.tag==='button'&&text(n)==='Проверить доступ');assert.ok(button);
 const checking=button.props.onClick();await settle();assert.equal(calls.length,1);assert.equal(button.props.disabled,true);
 assert.equal(calls[0][1].method||'GET','GET');assert.equal(view.state.companyReady,false);
 checked.resolve({ok:true,status:200,json:async()=>({user:employee,csrf:'synthetic',companies:[{...company,active:true}]})});await checking;await settle();
 assert.equal(find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused')),undefined);
 assert.equal(view.state.companyReady,false);assert.equal(view.state.companyId,null);
 const picker=find(view.container,n=>n.tag==='button'&&n.props.class==='company-card');assert.ok(picker);assert.equal(picker.props.disabled,false);
 assert.equal(calls.length,1,'restoration must not automatically enter the workspace or fetch financial data');
 globalThis.fetch=priorFetch;
});

test('failed paused-screen recheck leaves the screen blocked and shows the error',async t=>{
 const {view}=await fixture(t,async()=>{throw new Error('No financial requests expected');},reportEntryApp);
 Object.assign(view.state,{user:{...user,role:'employee',holding_role:null},companyReady:false,companyId:null,boot:{...bootstrapBody(),companies:[{...company,active:false}]}});await settle();
 const calls=[];globalThis.fetch=async(url,options={})=>{calls.push([url,options]);return {ok:false,status:503,json:async()=>({detail:'Synthetic access check unavailable'})};};
 await find(view.container,n=>n.tag==='button'&&text(n)==='Проверить доступ').props.onClick();await settle();
 assert.deepEqual(calls.map(([url])=>url),['/api/companies']);assert.equal(view.state.companyReady,false);assert.equal(view.state.boot.companies[0].active,false);
 const paused=find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused'));assert.ok(paused);assert.match(text(paused),/Не удалось проверить доступ\. Попробуйте ещё раз\./);
 assert.equal(all(view.container,n=>n.tag==='button'&&n.props.class==='company-card').length,0);
 assert.ok(find(paused,n=>n.tag==='button'&&text(n)==='Выйти'));
});

test('a successful check of still-paused staff access gives feedback without requesting financial data',async t=>{
 const {view}=await fixture(t,async()=>{throw new Error('No financial requests expected');},reportEntryApp);
 const staff={...user,role:'employee',holding_role:null};
 Object.assign(view.state,{user:staff,companyReady:false,companyId:null,boot:{...bootstrapBody(staff),companies:[{...company,active:false}]}});await settle();
 const calls=[];globalThis.fetch=async(url,options={})=>{calls.push([url,options]);return {ok:true,status:200,json:async()=>({user:staff,csrf:'synthetic',companies:[{...company,active:false}]})};};
 await find(view.container,n=>n.tag==='button'&&text(n)==='Проверить доступ').props.onClick();await settle();
 assert.deepEqual(calls.map(([url])=>url),['/api/companies']);assert.equal(calls[0][1].method||'GET','GET');
 const paused=find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused'));assert.ok(paused);
 assert.match(text(paused),/Доступ пока не восстановлен\./);assert.equal(view.state.companyReady,false);assert.equal(view.state.companyId,null);
 assert.equal(find(paused,n=>n.tag==='button'&&text(n)==='Проверить доступ').props.disabled,false);
});

test('paused access check never imports company choices belonging to another user',async t=>{
 const {view}=await fixture(t,async()=>{throw new Error('No financial requests expected');},reportEntryApp);
 Object.assign(view.state,{user:{...user,role:'employee',holding_role:null},companyReady:false,companyId:null,boot:{...bootstrapBody(),companies:[{...company,active:false}]}});await settle();
 globalThis.fetch=async()=>({ok:true,status:200,json:async()=>({user:{id:999,role:'admin',holding_role:'admin',permissions:['users','view']},csrf:'foreign-csrf',companies:[{id:99,name:'Foreign private company',code:'PRIVATE',active:true}]})});
 await find(view.container,n=>n.tag==='button'&&text(n)==='Проверить доступ').props.onClick();await settle();
 assert.equal(view.state.user,null);assert.equal(view.state.csrf,'');assert.deepEqual(view.state.boot.companies,[]);assert.equal(view.state.companyReady,false);
 assert.doesNotMatch(text(view.container),/Foreign private company|Управление компаниями/);
});

test('late paused-screen access response cannot restore an employee after logout',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}),reportEntryApp);
 const employee={...user,role:'employee',holding_role:null};
 Object.assign(view.state,{user:employee,companyReady:false,companyId:null,boot:{...bootstrapBody(employee),companies:[{...company,active:false}]}});await settle();
 const checked=deferred(),priorFetch=globalThis.fetch;
 globalThis.fetch=async(url,options)=>url==='/api/companies'?checked.promise:priorFetch(url,options);
 const checking=find(view.container,n=>n.tag==='button'&&text(n)==='Проверить доступ').props.onClick();await settle();
 await find(view.container,n=>n.tag==='button'&&text(n)==='Выйти').props.onClick();await settle();
 checked.resolve({ok:true,status:200,json:async()=>({user:employee,csrf:'old-token',companies:[{...company,active:true}]})});await checking;await settle();
 assert.equal(view.state.user,null);assert.equal(view.state.csrf,'');assert.deepEqual(view.state.boot.companies,[]);
 assert.equal(find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused')),undefined);
 assert.equal(all(view.container,n=>n.tag==='button'&&n.props.class==='company-card').length,0);
});

test('paused screen translates its heading and actions into Uzbek without other company details',async t=>{
 const prior=lang.value;t.after(()=>setLang(prior));setLang('uz');
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}),reportEntryApp);
 Object.assign(view.state,{user:{...user,role:'employee',holding_role:null},companyReady:false,companyId:null,boot:{...bootstrapBody(),companies:[{...company,active:false}]}});await settle();
 const paused=find(view.container,n=>String(n.props?.class||'').split(/\s+/).includes('company-paused'));assert.ok(paused);
 assert.doesNotMatch(text(paused),/[А-Яа-яЁё]/);assert.doesNotMatch(text(paused),/Other synthetic company/);
 const buttons=all(paused,n=>n.tag==='button');assert.equal(buttons.length,2);assert.ok(buttons.every(b=>text(b).trim()));
});

test('holding admin can explicitly reactivate a company when every workspace is suspended',async t=>{
 const calls=[];const {view}=await fixture(t,async(url,options)=>{
  calls.push([url,options]);assert.equal(url,`/api/admin/companies/${company.id}/availability`);
  return {ok:true,status:200,json:async()=>({company:{...company,active:true}})};
 },reportEntryApp);
 Object.assign(view.state,{user:{...user,role:'admin',holding_role:'admin'},companyReady:false,companyId:null,
  boot:{...bootstrapBody(),companies:[{...company,active:false},{...otherCompany,active:false}]}});await settle();calls.length=0;
 const toggle=find(view.container,n=>n.props?.['aria-controls']==='chooser-company-management');assert.ok(toggle);toggle.props.onClick();await settle();
 assert.equal(calls.length,0);
 find(view.container,n=>n.tag==='button'&&n.props.role==='switch'&&n.props['aria-label']===`Доступ к компании ${company.name}`).props.onClick();await settle();
 const confirmation=find(view.container,n=>n.tag==='form'&&n.props.class==='availability-form');
 find(confirmation,n=>n.tag==='textarea').props['onUpdate:modelValue']('Restore after administrator review');
 find(confirmation,n=>n.tag==='input'&&n.props.type==='checkbox').props['onUpdate:modelValue'](true);await settle();
 await confirmation.props.onSubmit({preventDefault(){}});await settle();
 assert.equal(calls.length,1);assert.deepEqual(JSON.parse(calls[0][1].body),{active:true,expected_active:false,reason:'Restore after administrator review'});
 assert.equal(view.state.boot.companies.find(c=>c.id===company.id).active,true);
 const companyButtons=all(view.container,n=>n.tag==='button'&&n.props.class==='company-card');assert.equal(companyButtons[0].props.disabled,false);assert.equal(companyButtons[1].props.disabled,true);
});

async function fixture(t,handle,component=appComponent,startupMe=null) {
  const keys=['window','location','document','fetch','Document','ShadowRoot'];
  const original=keys.map(key=>[key,Object.getOwnPropertyDescriptor(globalThis,key)]);
  const originalCreate=Object.getOwnPropertyDescriptor(URL,'createObjectURL');
  const originalRevoke=Object.getOwnPropertyDescriptor(URL,'revokeObjectURL');
  const files={blobs:0,anchors:0,clicks:0},listeners=new Map();
  globalThis.window={addEventListener(){},removeEventListener(){},localStorage:{getItem(){return null;}},matchMedia(){return {matches:false};}};
  let hash='#home';globalThis.location={get hash(){return hash;},set hash(value){hash=value?'#'+String(value).replace(/^#/,''):'';},origin:'https://isolated.test'};
  globalThis.document={hidden:true,activeElement:null,
    addEventListener(type,callback,capture){listeners.set(type+':'+!!capture,callback);},
    removeEventListener(type,callback,capture){if(listeners.get(type+':'+!!capture)===callback)listeners.delete(type+':'+!!capture);},
    querySelector(){return {scrollIntoView(){}};},
    createElement(tag){assert.equal(tag,'a');files.anchors++;return {dataset:{},click(){files.clicks++;},remove(){}};},
    body:{append(){}}};
  URL.createObjectURL=()=>{files.blobs++;return 'blob:synthetic-file';};
  URL.revokeObjectURL=()=>{};
  globalThis.fetch=async(url,options={})=>{
    if(url==='/api/me')return startupMe||{ok:false,status:401,json:async()=>({detail:'Synthetic unauthenticated startup'})};
    if(url==='/api/logout')return {ok:true,status:200,json:async()=>({ok:true})};
    if(url==='/api/companies')return {ok:true,status:200,json:async()=>({user,csrf:'synthetic',companies:[company]})};
    return handle(url,options);
  };
  let view,unmounted=false,cleaned=false;
  const unmount=()=>{if(view&&!unmounted){unmounted=true;view.unmount();}};
  const cleanup=()=>{
    if(cleaned)return;cleaned=true;
    unmount();
    for(const [key,descriptor] of original)if(descriptor)Object.defineProperty(globalThis,key,descriptor);else delete globalThis[key];
    if(originalCreate)Object.defineProperty(URL,'createObjectURL',originalCreate);else delete URL.createObjectURL;
    if(originalRevoke)Object.defineProperty(URL,'revokeObjectURL',originalRevoke);else delete URL.revokeObjectURL;
  };t.after(cleanup);
  view=mount(component);await settle();
  Object.assign(view.state,{user,csrf:'synthetic',boot:{accounts:[],categories:[],roles:{},companies:[company],today:'2026-10-10'},companyId:2,companyReady:true});
  await settle();
  return {view,files,listeners,unmount,cleanup};
}

test('no new hiding, legacy banks remain accessible by currency and can only be restored after confirmation',async t=>{
 const editor={...user,permissions:['view','write','pay_bank','ledger'],sections:{accounts:'edit',ledger:'edit'}};
 const bank={id:21,name:'Local bank',kind:'bank',currency:'UZS',opening:'0',balance:'10',opening_date:'2026-10-01',archived:false,hidden_from_list:true};
 const cash={...bank,id:22,kind:'cash',name:'Cash desk',hidden_from_list:false};
 const dollar={...bank,id:23,name:'Dollar bank',currency:'USD',hidden_from_list:true};
 const archived={...bank,id:24,name:'Archived bank',archived:true};
 const writes=[],reads=[];
 const ok=data=>({ok:true,status:200,json:async()=>data});
 const {view}=await fixture(t,async(url,options)=>{
  if(options.method==='POST'){
   const body=JSON.parse(options.body);
   writes.push([url,options.headers['X-Company-ID'],body]);
   bank.hidden_from_list=body.hidden;
   return ok({ok:true});
  }
  reads.push(url);
  const accounts=[{...bank},cash,dollar];
  if(url==='/api/bootstrap')return ok({...bootstrapBody(editor),accounts});
  if(url==='/api/accounts?archived=false&include_statement_balance=true')return ok(accounts);
  if(url==='/api/accounts?archived=true&include_statement_balance=true')return ok([archived]);
  assert.fail(url);
 });
 Object.assign(view.state,{user:editor,companyId:otherCompany.id,boot:bootstrapBody(editor),currency:'UZS'});
 await view.state.go('accounts');await settle();
 const button=label=>find(view.container,n=>n.tag==='button'&&text(n).trim()===label);
 const click=async label=>{const node=button(label);assert.ok(node,label);await node.props.onClick();await settle();};
 const names=()=>all(view.container,n=>n.props?.class==='ac-top').map(n=>text(find(n,child=>child.tag==='b')));
 const toolbar=find(view.container,n=>n.props?.['aria-label']==='Показать счета');
 assert.deepEqual(all(toolbar,n=>n.tag==='button').map(text),['Активные','Архив']);
 assert.deepEqual(names(),[cash.name,bank.name]);
 assert.ok(!button('Скрыть карточку'));
 assert.ok(button('Перенести операции на другой банк'));
 assert.match(text(view.container),/Ранее скрытые счета/);
 assert.equal(view.state.accountGroups.regular.length,1);
 await click('Архив');
 assert.deepEqual(names(),[archived.name]);
 assert.doesNotMatch(text(view.container),/Ранее скрытые счета|Вернуть в активные|Скрыть карточку/);
 await click('Активные');
 await click('USD');
 assert.deepEqual(names(),[dollar.name]);
 assert.doesNotMatch(text(view.container),/Добавьте первый счёт/);
 await click('UZS');
 await click('Вернуть в активные');
 assert.match(text(view.container),/Local bank.*Снова скрыть/);
 await click('Отмена');
 assert.deepEqual(writes,[]);
 assert.deepEqual(names(),[cash.name,bank.name]);
 await click('Вернуть в активные');
 const dialog=find(view.container,n=>n.props?.role==='dialog');
 await dialog.props.onSubmit({preventDefault(){}});await settle();
 assert.deepEqual(writes,[['/api/accounts/21/card-visibility',String(otherCompany.id),{hidden:false}]]);
 assert.deepEqual(reads.slice(-2),['/api/bootstrap','/api/accounts?archived=false&include_statement_balance=true']);
 assert.equal(view.state.boot.accounts[0].hidden_from_list,false);
 assert.deepEqual(names(),[bank.name,cash.name]);
 assert.doesNotMatch(text(view.container),/Ранее скрытые счета|Вернуть в активные|Скрыть карточку|Перенести операции на другой банк/);
});

test('read-only accounts still show hidden bank cards without the restore action',async t=>{
 const bank={id:21,name:'Hidden bank',kind:'bank',currency:'UZS',hidden_from_list:true,archived:false,balance:'10',opening:'0'};
 const calls=[];
 const {view}=await fixture(t,async(url,opts)=>{calls.push(opts.method||'GET');return {ok:true,status:200,json:async()=>[bank]};});
 const reader={...user,permissions:['view','write'],sections:{accounts:'view'}};
 Object.assign(view.state,{user:reader,boot:bootstrapBody(reader),currency:'UZS'});
 await view.state.go('accounts');await settle();
 assert.deepEqual(calls,['GET']);
 assert.match(text(view.container),/Ранее скрытые счета/);
 assert.doesNotMatch(text(view.container),/Добавьте первый счёт/);
 assert.match(text(view.container),/Hidden bank/);
 assert.doesNotMatch(text(view.container),/Вернуть в активные|Скрыть карточку/);
});

test('account card warns finance about un reconciled statements but never the sales role',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>([])}));
 const account={id:21,name:'Synthetic bank',kind:'bank',currency:'UZS',opening:'0',balance:'10',opening_date:'2026-10-01',unreconciled_statements:2};
 view.state.user={...user,role:'finance',permissions:['view','ledger','pay_bank']};view.state.boot={...view.state.boot,accounts:[account]};view.state.rows=[account];view.state.currency='UZS';view.state.page='accounts';await settle();
 assert.match(text(view.container),/Есть строки выписки на разбор/);assert.match(text(view.container),/Разобрать/);
 view.state.user={...user,role:'sales',permissions:['view','ledger','pay_bank']};await settle();assert.doesNotMatch(text(view.container),/Есть строки выписки на разбор/);
});

test('request cards and paginated table retain the server due-date order in each company and explain it in RU and UZ',async t=>{
 const prior=lang.value;t.after(()=>setLang(prior));setLang('ru');
 const request=(id,date)=>({id,number:`CF-${String(id).padStart(5,'0')}`,date,status:'approved',currency:'UZS',amount:'10.00',counterparty:`Synthetic supplier ${id}`,purpose:'Synthetic expense',account:'Synthetic bank',priority:'normal',actions:[]});
 const cards=[request(91,'2026-10-05'),request(3,'2026-10-10'),request(70,'2026-10-13')];
 const table=Array.from({length:16},(_,index)=>({...request(100-index,`2026-10-${String(index+1).padStart(2,'0')}`),status:'paid'}));
 const calls=[];let mode='cards';
 const {view}=await fixture(t,async(url,options)=>{
  assert.ok(url.startsWith('/api/requests?'));const params=new URL(url,'https://isolated.test').searchParams,page=Number(params.get('page')),size=Number(params.get('page_size'));
  assert.equal(size,15);
  calls.push({company:options.headers['X-Company-ID'],params});
  const ordered=mode==='cards'?cards:table;return {ok:true,status:200,json:async()=>({items:ordered.slice((page-1)*size,page*size),total:ordered.length})};
 });
 Object.assign(view.state,{page:'requests',user:{...user,permissions:['view','ledger','request']},boot:bootstrapBody(),currency:'UZS'});await settle();
 const cardNumbers=()=>all(view.container,node=>node.tag==='section'&&String(node.props.class||'').split(/\s+/).includes('rq-card')).map(node=>text(node).match(/CF-\d+/)?.[0]);
 const tableNumbers=()=>all(find(view.container,node=>node.tag==='tbody'),node=>node.tag==='tr').map(node=>text(node).match(/CF-\d+/)?.[0]);
 for(const companyId of [2,3]){
  view.state.companyId=companyId;view.state.listPage=1;await view.state.load();await settle();
  assert.deepEqual(cardNumbers(),cards.map(row=>row.number));assert.match(text(view.container),/Сначала ранние сроки оплаты: просроченные, затем сегодняшние и ближайшие/);assert.equal(calls.at(-1).company,String(companyId));
 }
 mode='table';view.state.requestArchive='archived';view.state.requestStatus='paid';await view.state.load();await settle();assert.deepEqual(tableNumbers(),table.slice(0,15).map(row=>row.number));
 assert.equal(view.state.listPages,2);
 assert.equal(find(view.container,node=>node.tag==='button'&&text(node).trim()==='Далее →'),undefined);
 await view.state.loadMoreRequests();await settle();assert.deepEqual(tableNumbers(),table.map(row=>row.number));assert.equal(view.state.listPage,2);assert.equal(view.state.moreRequestsAvailable,false);assert.equal(calls.at(-1).params.get('page_size'),'15');assert.equal(calls.at(-1).params.get('archive'),'archived');assert.equal(calls.at(-1).params.get('state'),'paid');
 assert.equal(calls.some(call=>call.params.has('sort')||call.params.has('order')),false);
 setLang('uz');await settle();assert.match(text(view.container),/Avval eng erta to‘lov muddatlari: muddati o‘tgan, so‘ng bugungi va yaqin kunlardagi arizalar/);
});


test('ordinary selection never loads reports after denied permission or failed bootstrap',async t=>{
  for(const failure of ['no_export','bootstrap_rejected']){
    const calls=[];const {view,cleanup}=await fixture(t,async(url,options)=>{
      calls.push({url,companyId:options.headers['X-Company-ID']});
      if(url==='/api/bootstrap')return failure==='bootstrap_rejected'?{ok:false,status:403,json:async()=>({detail:'Synthetic company denied'})}:{ok:true,status:200,json:async()=>bootstrapBody({...user,role:'employee',permissions:['request']})};
      return {ok:true,status:200,json:async()=>({items:[],total:0})};
    },reportEntryApp);
    view.state.chooseCompany();await settle();await view.state.selectCompany(2);await settle();
    assert.equal(calls.filter(call=>/^\/api\/(?:business-projects|report-archives)/.test(call.url)).length,0);
    assert.notEqual(view.state.page,'reports');assert.equal(location.hash,'#home');assert.ok(calls.every(call=>call.companyId==='2'));
    if(failure==='no_export'){
      assert.equal(view.state.companyReady,true);assert.equal(find(view.container,node=>node.tag==='button'&&text(node).trim()==='Архив отчётов'),undefined);
    }else {assert.equal(view.state.companyReady,false);assert.equal(view.state.error,'Synthetic company denied');}cleanup();
  }
});

test('unfinished forms still prevent ordinary company selection',async t=>{
  const calls=[];const {view}=await fixture(t,async(url,options)=>{calls.push({url,options});return {ok:true,status:200,json:async()=>bootstrapBody()};});
  view.state.saving=true;await view.state.selectCompany(3);view.state.saving=false;
  view.state.reportEditing=true;view.state.chooseCompany();await settle();view.state.reportEditing=false;
  assert.equal(calls.length,0);assert.equal(view.state.companyId,2);assert.equal(view.state.page,'home');
});

test('a late ordinary company bootstrap cannot restore selection after logout, unmount or a newer company',async t=>{
  for(const cancellation of ['logout','unmount','company']){
    const response=deferred(),calls=[];let pendingSignal;
    const {view,unmount,cleanup}=await fixture(t,async(url,options)=>{
      calls.push({url,companyId:options.headers['X-Company-ID']});
      if(url==='/api/bootstrap'&&options.headers['X-Company-ID']==='2'){pendingSignal=options.signal;return {ok:true,status:200,json:()=>response.promise};}
      return {ok:true,status:200,json:async()=>bootstrapBody()};
    },reportEntryApp);
    view.state.chooseCompany();await settle();const pending=view.state.selectCompany(2);await settle();
    assert.equal(view.state.companyReady,false);assert.equal(view.state.page,'home');
    if(cancellation==='logout')await view.state.logout();else if(cancellation==='unmount')unmount();else await view.state.selectCompany(3);
    assert.equal(pendingSignal.aborted,true);response.resolve(bootstrapBody());await pending;await settle();
    assert.equal(calls.filter(call=>/^\/api\/(?:business-projects|report-archives)/.test(call.url)).length,0);assert.notEqual(view.state.page,'business');assert.equal(location.hash,'#home');
    if(cancellation==='company')assert.equal(view.state.companyId,3);else if(cancellation==='logout')assert.equal(view.state.companyId,null);cleanup();
  }
});

for(const action of ['logout','chooseCompany','unmount']) {
  test(`mounted App cancels a private download on ${action} and ignores its late body`,async t=>{
    const body=deferred();let signal,headers;
    const {view,files,listeners,unmount}=await fixture(t,async(url,options)=>{
      assert.equal(url,'https://isolated.test/api/export/report.pdf?year=2026&company_id=2');
      signal=options.signal;headers=options.headers;
      // Deliberately allow the cached body to resolve after abort, exercising
      // the application's epoch check as well as network cancellation.
      return {ok:true,status:200,redirected:false,
        headers:new Headers({'content-type':'application/pdf','content-disposition':'attachment; filename=synthetic.pdf'}),
        blob:()=>body.promise};
    });
    let prevented=false;
    const link={href:'https://isolated.test/api/export/report.pdf?year=2026&company_id=2',hasAttribute(){return false;}};
    const download=view.state.downloadFile({button:0,target:{closest(){return link;}},preventDefault(){prevented=true;}});
    await settle();
    assert.equal(prevented,true);assert.equal(headers['X-Company-ID'],'2');
    assert.equal(signal.aborted,false);assert.equal(view.state.globalProgress.active,true);
    assert.equal(view.state.globalProgress.completed,1);assert.equal(view.state.globalProgress.total,3);
    if(action==='logout')await view.state.logout();
    else if(action==='chooseCompany'){view.state.chooseCompany();await settle();}
    else unmount();
    assert.equal(signal.aborted,true);
    const afterCancellation={...view.state.globalProgress};
    body.resolve(new Blob(['Synthetic private file']));await download;await settle();
    assert.deepEqual(files,{blobs:0,anchors:0,clicks:0});
    assert.deepEqual(view.state.globalProgress,afterCancellation,'late stages must not revive progress');
    if(action==='logout'){
      assert.equal(view.state.user,null);assert.equal(view.state.companyId,null);
      assert.deepEqual(view.state.globalProgress,idle);
    }
    if(action==='chooseCompany')assert.equal(view.state.companyId,null);
    if(action==='unmount')assert.equal(listeners.size,0);
  });
}

test('mounted App ignores a late checked API response after logout without restoring the session',async t=>{
  const response=deferred();let signal;
  const {view}=await fixture(t,(url,options)=>{assert.equal(url,'/api/accounts');signal=options.signal;return response.promise;});
  const request=view.state.api('/api/accounts');
  const rejected=assert.rejects(request,{name:'AbortError'});
  await view.state.logout();
  assert.equal(signal.aborted,true);assert.equal(view.state.user,null);
  response.resolve({ok:true,status:200,json:async()=>[{id:7,name:'Synthetic cached account'}]});
  await rejected;await settle();
  assert.equal(view.state.user,null);assert.deepEqual(view.state.globalProgress,idle);
});

test('mounted App tracks requests without a global floating progress overlay',async t=>{
  const response=deferred(),body=deferred();
  const {view}=await fixture(t,url=>{assert.equal(url,'/api/accounts');return response.promise;});
  const request=view.state.api('/api/accounts');await settle();
  const bar=()=>find(view.container,node=>node.props?.role==='progressbar');
  assert.equal(view.state.globalProgress.active,true);assert.equal(bar(),undefined);
  response.resolve({ok:true,status:200,json:()=>body.promise});await settle();
  assert.equal(view.state.globalProgress.completed,0);assert.equal(bar(),undefined);
  body.resolve([{id:7,name:'Synthetic account'}]);assert.deepEqual(await request,[{id:7,name:'Synthetic account'}]);
  await settle();
  assert.equal(view.state.globalProgress.active,false);assert.equal(view.state.globalProgress.error,'');
  assert.equal(view.state.globalProgress.completed,1);assert.equal(bar(),undefined);
});

test('sales has only overview and calendar, saves expected income and cannot confirm actual income',async t=>{
  const sales={...user,role:'sales',company_role:'sales',role_label:'Отдел продаж',permissions:['overview','receipts']};
  const income={id:8,type:'income',name:'Synthetic income'},account={id:7,kind:'bank',name:'Synthetic bank',currency:'UZS'};
  const planned={id:9,account_id:7,category_id:8,counterparty:'Synthetic buyer',amount:'1200',currency:'UZS',date:'2026-10-11',status:'expected'};
  const calls=[];
  const {view}=await fixture(t,async(url,options)=>{
    calls.push({url,options});
    if(url==='/api/receipts')return {ok:true,status:200,json:async()=>options.method==='POST'?{ok:true,id:9}:[planned]};
    if(url==='/api/bootstrap')return {ok:true,status:200,json:async()=>({...bootstrapBody(sales),accounts:[account],categories:[income]})};
    assert.match(url,/^\/api\/dashboard\?/);return {ok:true,status:200,json:async()=>({forecast:[{date:'2026-10-12',opening:'0',incoming:'1200',outgoing:'0',balance:'1200',account_shortfalls:[],events:[{...planned,kind:'in',name:planned.counterparty,overdue:true}]}],reserve:'0'})};
  });
  Object.assign(view.state,{user:sales,boot:{...bootstrapBody(sales),accounts:[account],categories:[income]}});await settle();
  assert.deepEqual(view.state.nav.map(item=>item[0]),['home','calendar','profile']);
  assert.deepEqual(view.state.navSections.flatMap(group=>group.items.map(item=>item[0])),['home','calendar']);
  const businessNav=all(view.container,node=>node.tag==='button'&&/^nav-i(?: |$)/.test(node.props?.class||'')).map(text);
  assert.ok(businessNav.some(label=>label.includes('Обзор')));assert.ok(businessNav.some(label=>label.includes('Календарь')));
  for(const forbidden of ['accounts','report','requests','ledger','budgets','users']){await view.state.go(forbidden);await view.state.goWith(forbidden);assert.equal(view.state.page,'home');}
  assert.equal(calls.length,0);
  const calendar=find(view.container,node=>node.tag==='button'&&text(node).trim()==='Календарь');calendar.props.onClick();await settle();
  assert.equal(view.state.page,'calendar');
  assert.equal(find(view.container,node=>node.tag==='button'&&text(node)==='Подтвердить приход'),undefined);
  view.state.transaction(planned,true);assert.equal(view.state.modal,null);
  find(view.container,node=>node.tag==='button'&&text(node).trim()==='План поступления').props.onClick();await settle();
  assert.equal(view.state.modal.title,'Ожидаемое поступление');
  Object.assign(view.state.form,{account_id:7,category_id:8,amount:'1200',date:'2026-10-11',counterparty:'Synthetic buyer'});
  await view.state.save();await settle();
  const writes=calls.filter(call=>call.options.method==='POST');assert.equal(writes.length,1);assert.equal(writes[0].url,'/api/receipts');
  assert.deepEqual(JSON.parse(writes[0].options.body),{account_id:7,category_id:8,amount:'1200',date:'2026-10-11',counterparty:'Synthetic buyer',inn:'',note:'',version:null});
  assert.equal(view.state.modal,null);assert.equal(view.state.page,'calendar');
  assert.equal(all(view.container,node=>node.tag==='a'&&/^\/api\//.test(node.props.href||'')).length,0);
});

test('sales assignment stays restricted even with stale acting director rights',async t=>{
  const calls=[];const {view}=await fixture(t,async(...args)=>{calls.push(args);return {ok:true,status:200,json:async()=>({})};});
  view.state.user={...user,role:'director',company_role:'sales',permissions:['view','overview','receipts','export','download','write','users','schedule']};await settle();
  assert.deepEqual(view.state.nav.map(item=>item[0]),['home','calendar','profile']);
  assert.equal(view.state.has('download'),false);assert.equal(view.state.has('write'),false);assert.equal(view.state.has('export'),false);
  await view.state.goWith('report');view.state.openRequest({id:99});assert.equal(view.state.page,'home');assert.equal(view.state.cardId,null);
  assert.equal(calls.length,0);
  view.state.user={...view.state.user,holding_role:'admin'};await settle();
  assert.ok(view.state.nav.some(item=>item[0]==='users'),'holding management remains available');
});

test('procurement edits an expected receipt with INN and note without actual-payment rights',async t=>{
  const buyer={...user,role:'procurement',company_role:'procurement',permissions:['request','calendar','counterparties','receipt_edit']};
  const account={id:7,kind:'bank',name:'Synthetic bank',currency:'UZS'},income={id:8,type:'income',name:'Synthetic income'};
  const planned={id:9,version:2,account_id:7,category_id:8,counterparty:'Synthetic buyer',inn:'001234567',note:'Invoice expected',amount:'1200',currency:'UZS',date:'2026-10-11',status:'expected',can_edit:true};
  const boot={...bootstrapBody(buyer),accounts:[account],categories:[income],counterparties:[{name:'Imported buyer',inn:'009876543'}]};
  const calls=[];const {view}=await fixture(t,async(url,options)=>{
    calls.push({url,options});
    if(url==='/api/bootstrap')return {ok:true,status:200,json:async()=>boot};
    if(url.startsWith('/api/receipt-counterparties?'))return {ok:true,status:200,json:async()=>({items:[{id:1,name:'Imported buyer',inn:'009876543'}]})};
    if(url==='/api/receipts/9')return {ok:true,status:200,json:async()=>({id:9,version:3})};
    if(url==='/api/receipts')return {ok:true,status:200,json:async()=>[planned]};
    assert.match(url,/^\/api\/dashboard\?/);return {ok:true,status:200,json:async()=>({forecast:[{date:'2026-10-12',opening:'0',incoming:'1200',outgoing:'0',balance:'1200',account_shortfalls:[],events:[{...planned,kind:'in',name:planned.counterparty,overdue:true}]}],reserve:'0'})};
  });
  Object.assign(view.state,{user:buyer,boot});await settle();
  assert.deepEqual(view.state.nav.map(n=>n[0]),['requests','calendar','counterparties','profile']);
  assert.equal(view.state.has('write'),false);assert.equal(view.state.has('download'),false);
  await view.state.go('calendar');await settle();
  assert.equal(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Подтвердить приход'),undefined);
  find(view.container,n=>n.tag==='button'&&text(n).trim()==='Редактировать').props.onClick();await settle();
  const fields=view.state.modal.fields.map(f=>f.key);
  assert.ok(fields.indexOf('counterparty')<fields.indexOf('amount'));assert.ok(fields.includes('inn'));assert.ok(fields.includes('note'));
  view.state.form.counterparty='Imported buyer';view.state.receiptPartyChanged();await new Promise(resolve=>setTimeout(resolve,320));await settle();assert.equal(view.state.form.inn,'009876543');
  view.state.form.note='Updated expected date';await view.state.save();await settle();
  const writes=calls.filter(c=>c.options.method==='PUT');assert.equal(writes.length,1);assert.equal(writes[0].url,'/api/receipts/9');
  const body=JSON.parse(writes[0].options.body);assert.equal(body.version,2);assert.equal(body.inn,'009876543');assert.equal(body.note,'Updated expected date');
  assert.equal(calls.some(c=>c.url==='/api/ledger'),false);
});

test('file guard blocks ordinary and modified stale private links without starting a network download',async t=>{
  const calls=[];const {view,files}=await fixture(t,async(...args)=>{calls.push(args);throw Error('No file request expected');});
  view.state.user={...user,role:'finance',permissions:['view','export']};await settle();
  for(const modified of [{},{ctrlKey:true},{metaKey:true},{shiftKey:true}]){
    let prevented=false;const link={href:'https://isolated.test/api/export/report.pdf?year=2026&company_id=2',hasAttribute(){return false;}};
    await view.state.downloadFile({button:0,...modified,target:{closest(){return link;}},preventDefault(){prevented=true;}});
    assert.equal(prevented,true);
  }
  assert.equal(calls.length,0);assert.deepEqual(files,{blobs:0,anchors:0,clicks:0});
  assert.match(view.state.notice,/Скачивание файлов недоступно/);
});

test('finance downloads an available request attachment without general download rights',async t=>{
  const revokeTimers=[],setTimeoutBefore=globalThis.setTimeout;
  globalThis.setTimeout=(callback,delay,...args)=>{const timer=setTimeoutBefore(callback,delay,...args);if(delay===60000)revokeTimers.push(timer);return timer;};
  t.after(()=>{globalThis.setTimeout=setTimeoutBefore;for(const timer of revokeTimers)clearTimeout(timer);});
  const calls=[];
  const {view,files}=await fixture(t,async(url,options)=>{
    calls.push({url,options});
    return {ok:true,status:200,redirected:false,
      headers:new Headers({'content-type':'application/pdf','content-disposition':'attachment; filename=invoice.pdf'}),
      blob:async()=>new Blob(['Synthetic request invoice'])};
  });
  view.state.user={...user,role:'finance',permissions:['view','export']};await settle();
  assert.equal(view.state.has('download'),false);
  let prevented=false;const link={href:'https://isolated.test/api/request-documents/9?company_id=2',hasAttribute(){return false;}};
  await view.state.downloadFile({button:0,target:{closest(){return link;}},preventDefault(){prevented=true;}});await settle();
  assert.equal(prevented,true);assert.equal(calls.length,1);assert.equal(calls[0].url,link.href);
  assert.equal(calls[0].options.headers['X-Company-ID'],'2');assert.equal(calls[0].options.credentials,'same-origin');
  assert.deepEqual(files,{blobs:1,anchors:1,clicks:1});
  assert.equal(view.state.globalProgress.active,false);assert.equal(view.state.globalProgress.error,'');
  assert.equal(view.state.globalProgress.completed,3);assert.equal(view.state.globalProgress.total,3);
});

for(const status of [403,404]) {
  test(`finance request attachment denied with ${status} never creates a browser download`,async t=>{
    const calls=[];let bodies=0;const message=`Synthetic attachment access ${status}`;
    const {view,files}=await fixture(t,async(url,options)=>{
      calls.push({url,options});return {ok:false,status,json:async()=>({detail:message}),blob:async()=>{bodies++;return new Blob(['Forbidden file']);}};
    });
    view.state.user={...user,role:'finance',permissions:['view','export']};await settle();
    assert.equal(view.state.has('download'),false);
    const link={href:'https://isolated.test/api/request-documents/9?company_id=2',hasAttribute(){return false;}};
    await view.state.downloadFile({button:0,target:{closest(){return link;}},preventDefault(){}});await settle();
    assert.equal(calls.length,1);assert.equal(calls[0].options.headers['X-Company-ID'],'2');assert.equal(bodies,0);
    assert.deepEqual(files,{blobs:0,anchors:0,clicks:0});assert.equal(view.state.globalProgress.active,false);
    assert.equal(view.state.globalProgress.error,message);
  });
}

test('finance request attachment is cancelled when the company changes and ignores its late body',async t=>{
  const body=deferred();let signal;
  const {view,files}=await fixture(t,async(url,options)=>{
    assert.equal(url,'https://isolated.test/api/request-documents/9?company_id=2');assert.equal(options.headers['X-Company-ID'],'2');signal=options.signal;
    return {ok:true,status:200,redirected:false,
      headers:new Headers({'content-type':'application/pdf','content-disposition':'attachment; filename=invoice.pdf'}),blob:()=>body.promise};
  });
  view.state.user={...user,role:'finance',permissions:['view','export']};await settle();
  assert.equal(view.state.has('download'),false);
  const link={href:'https://isolated.test/api/request-documents/9?company_id=2',hasAttribute(){return false;}};
  const download=view.state.downloadFile({button:0,target:{closest(){return link;}},preventDefault(){}});await settle();
  assert.equal(signal.aborted,false);assert.equal(view.state.globalProgress.active,true);
  view.state.chooseCompany();await settle();assert.equal(signal.aborted,true);assert.equal(view.state.companyId,null);
  const cancelled={...view.state.globalProgress};body.resolve(new Blob(['Late request invoice']));await download;await settle();
  assert.deepEqual(files,{blobs:0,anchors:0,clicks:0});assert.deepEqual(view.state.globalProgress,cancelled);
});

test('treasury viewing preserves report tabs but CSV templates, ledger exports and attachments require download permission',async t=>{
  const {view}=await fixture(t,async()=>{throw Error('No file request expected');});
  for(const canDownload of [false,true]){
    view.state.user={...user,role:canDownload?'director':'finance',permissions:['view','ledger','import','export',...(canDownload?['download']:[])]};
    view.state.page='ledger';await settle();
    assert.deepEqual(view.state.reportTabs.map(item=>item[0]),['report']);
    assert.equal(all(view.container,node=>node.tag==='a'&&node.props.href?.includes('/api/export/ledger.csv')).length,canDownload?1:0);
    view.state.page='import';await settle();
    assert.equal(all(view.container,node=>node.tag==='a'&&node.props.href?.includes('/api/import/template.csv')).length,canDownload?1:0);
    view.state.documents={ledger:{id:1,reference:'Synthetic document'},rows:[{filename:'Synthetic ledger.pdf',can_download:canDownload,url:'/api/documents/7'}]};await settle();
    assert.match(text(view.container),/Synthetic ledger.pdf/);
    assert.equal(all(view.container,node=>node.tag==='a'&&node.props.href?.includes('/api/documents/7')).length,canDownload?1:0);
    view.state.documents=null;
  }
});


test('personal section modes hide exact report tabs and block navigation to hidden modules',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>({items:[]})}));
 view.state.user={...user,sections:{home:'view',accounts:'hidden',ledger:'view',report:'hidden'}};
 await settle();
 assert.deepEqual(view.state.nav.map(n=>n[0]).sort(),['home','ledger','profile'].sort());
 assert.equal(view.state.canNavigate('report'),false);assert.equal(view.state.canNavigate('accounts'),false);
});
test('read-only section mode hides write controls without removing read access',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>({items:[]})}));
 view.state.user={...user,permissions:['view','ledger','write','import'],sections:{home:'view',ledger:'view'}};
 view.state.page='ledger';await settle();
 assert.equal(view.state.has('ledger'),true);assert.equal(view.state.has('write'),false);assert.equal(view.state.has('import'),false);
 assert.equal(all(view.container,n=>n.tag==='button'&&text(n).includes('Новая операция')).length,0);
});

test('administration catalogs drill down and obey the existing catalog section visibility',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>({})}));
 view.state.user={...user,holding_role:'admin',permissions:['view','catalog','users','audit','counterparties']};await settle();
 const admin=find(view.container,n=>n.tag==='button'&&text(n).trim()==='Администрирование');assert.ok(admin);
 assert.ok(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Отделы'));
 const catalogs=find(view.container,n=>n.tag==='button'&&text(n).trim()==='Справочники');catalogs.props.onClick();await settle();
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Отделы'),undefined);
 catalogs.props.onClick();await settle();
 const sectionNames=view.state.allNav.map(n=>n[0]);view.state.user={...user,sections:Object.fromEntries(sectionNames.map(k=>[k,k==='categories'?'hidden':'view']))};await settle();
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Отделы'),undefined);
 assert.ok(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Пользователи'));
});

test('holding admin confirms a versioned operation deletion in the selected company',async t=>{
 const calls=[];const admin={...user,holding_role:'admin',role:'admin',permissions:['view','ledger','write','download']};
 const {view}=await fixture(t,async(url,options)=>{calls.push({url,options});return {ok:true,status:200,json:async()=>url==='/api/bootstrap'?bootstrapBody(admin):url.startsWith('/api/ledger?')?{items:[],total:0}:{id:8,deleted:true}};});
 view.state.user=admin;view.state.page='ledger';view.state.rows=[{id:8,date:'2026-10-10',kind:'in',amount:'100',currency:'UZS',account:'Synthetic',reference:'SYNTHETIC-DELETE',edit_token:'a'.repeat(64),can_delete:true}];await settle();
 const button=find(view.container,n=>n.tag==='button'&&text(n).trim()==='Удалить');assert.ok(button);button.props.onClick();await settle();
 assert.equal(calls.length,0,'opening confirmation never deletes');assert.equal(view.state.modal.saveLabel,'Удалить');assert.match(text(view.container),/SYNTHETIC-DELETE/);
 view.state.form.reason='Synthetic mistaken movement';await view.state.save();await settle();
 const call=calls.find(c=>c.options.method==='DELETE');assert.ok(call);assert.equal(call.url,'/api/ledger/8');assert.equal(call.options.headers['X-Company-ID'],'2');assert.equal(call.options.headers['Content-Type'],'application/json');assert.equal(JSON.parse(call.options.body).expected,'a'.repeat(64));assert.equal(view.state.modal,null);
 view.state.showDeletedOperations=true;await view.state.load();assert.ok(calls.some(c=>c.url.includes('include_deleted=true')));
});
test('company director has no operation delete button and a failed delete keeps its reason',async t=>{
 const {view}=await fixture(t,async()=>({ok:false,status:409,json:async()=>({detail:'Synthetic changed operation'})}));
 const row={id:9,date:'2026-10-10',kind:'out',amount:'1',currency:'UZS',account:'Synthetic',reference:'SYNTHETIC-CONFLICT',edit_token:'b'.repeat(64),can_delete:true};
 view.state.user={...user,permissions:['view','ledger','write']};view.state.page='ledger';view.state.rows=[row];await settle();
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Удалить'),undefined);
 view.state.user={...user,holding_role:'admin',permissions:['view','ledger','write']};view.state.deleteOperation(row);view.state.form.reason='Keep reason on conflict';await view.state.save();await settle();assert.equal(view.state.form.reason,'Keep reason on conflict');assert.match(text(view.container),/Synthetic changed operation/);
});


const bankStatementsComponent=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url));
const bankDailyComponent=await compileComponent(new URL('../src/overview/BankStatementDaily.vue',import.meta.url));
const bankApp=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./OperationProgress.vue':progressComponent,'./PeriodFilter.vue':periodComponent,'./BankStatements.vue':bankStatementsComponent,'./overview/BankStatementDaily.vue':bankDailyComponent});

function mountedComponent(vnode,type){
 if(!vnode)return null;
 if(vnode.component){if(vnode.component.type===type)return vnode.component;return mountedComponent(vnode.component.subTree,type);}
 if(Array.isArray(vnode.children))for(const child of vnode.children){const match=mountedComponent(child,type);if(match)return match;}
 return null;
}

test('bank preview shortcut opens Cash Flow from operations without posting the statement',async t=>{
 const calls=[];const account={id:21,name:'Synthetic bank',kind:'bank',currency:'UZS'};
 const statement={id:7,status:'preview',preview_token:'synthetic-token',full_reconciliation:true,account:{id:21,name:'Synthetic bank',currency:'UZS'},statement:{account_number:'SYNTHETIC',ready:true,balance_matches:true,declared_totals_match:true,credit_total:'10.00',debit_total:'20.00',opening_balance:'100.00',closing_balance:'90.00',period_from:'2026-10-10',period_to:'2026-10-10'},rows:[{id:1,direction:'out',amount:'20.00',status:'outgoing_candidate',date:'2026-10-10'}]};
 const {view}=await fixture(t,async(url,options)=>{calls.push({url,method:options.method||'GET'});return {ok:true,status:200,json:async()=>url.includes('/preview?')?statement:url.startsWith('/api/report?')?{currency:'UZS',year:2026,company_id:2,scenario:'A',as_of:'2026-10-10'}:{items:[],total:0}};},bankApp);
 const accountant={...user,role:'accountant',company_role:'accountant',permissions:['ledger','pay_bank']};
 Object.assign(view.state,{user:accountant,page:'ledger',boot:{...bootstrapBody(accountant),accounts:[account]},cashFlowBasis:'osv'});await settle();
 const child=mountedComponent(view.app._instance.subTree,bankStatementsComponent);assert.ok(child);child.setupState.accountId='21';child.setupState.currency='UZS';await settle();
 await child.setupState.upload({target:{files:[{name:'synthetic.xls',size:100}],value:'file'}});await settle();
 assert.ok(calls.some(c=>c.url.includes('/api/bank-statements/preview?')));assert.equal(find(view.container,n=>n.tag==='button'&&text(n).includes('Открыть Cash Flow')),undefined);
 view.state.user={...accountant,permissions:['ledger','pay_bank','export']};await settle();
 const shortcut=find(view.container,n=>n.tag==='button'&&text(n).includes('Открыть Cash Flow'));assert.ok(shortcut);shortcut.props.onClick();await settle();
 assert.equal(view.state.page,'report');assert.equal(view.state.cashFlowBasis,'operations');assert.equal(location.hash,'#report');
 assert.ok(calls.some(c=>c.url.startsWith('/api/report?')));assert.equal(calls.some(c=>/bank-statements\/\d+\/commit/.test(c.url)),false);
});

test('bank reconciliation in Operations respects accountant rights, section read-only, and current company',async t=>{
 const calls=[];const accountant={...user,role:'accountant',company_role:'accountant',permissions:['ledger','pay_bank'],sections:{ledger:'edit',home:'hidden'}};
 const {view}=await fixture(t,async(url,options)=>{calls.push({url,company:options.headers['X-Company-ID']});return {ok:true,status:200,json:async()=>url.includes('/reviews')?{items:[{id:123,date:'2026-10-30',direction:'out',amount:'10',currency:'UZS',status:'review'}]}:url.startsWith('/api/ledger?')?{items:[],total:0}:{}}},bankApp);
 Object.assign(view.state,{user:accountant,boot:{...bootstrapBody(accountant),accounts:[{id:21,name:'Synthetic account ZUMA',kind:'bank',currency:'UZS'}]},page:'ledger'});await settle();
 assert.match(text(view.container),/Операции для проверки бухгалтера/);assert.ok(find(view.container,n=>n.tag==='input'&&n.props?.type==='file'));
 assert.match(text(view.container),/Повторная проверка загруженной выписки/);
 assert.match(text(view.container),/Выбор статьи комиссии не меняет общую настройку компании/);
 assert.doesNotMatch(text(view.container),/Для проведения поступлений и комиссий требуется право записи операций/);
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Новая операция'),undefined);
 assert.ok(calls.some(c=>c.url==='/api/bank-statements/reprocess/batches'&&c.company==='2'));
 assert.ok(calls.some(c=>c.url==='/api/bank-statements/reviews'&&c.company==='2'));
 view.state.user={...accountant,sections:{ledger:'view',home:'hidden'}};await settle();
 assert.equal(find(view.container,n=>n.tag==='input'&&n.props?.type==='file'),undefined);
 assert.doesNotMatch(text(view.container),/Повторная проверка загруженной выписки/);
 assert.doesNotMatch(text(view.container),/Найти заявку для сопоставления/);
 assert.match(text(view.container),/Операции для проверки бухгалтера/);
 view.state.companyId=3;view.state.boot={...bootstrapBody(accountant),accounts:[{id:22,name:'Synthetic account UZGERMED',kind:'bank',currency:'UZS'}]};view.state.user=accountant;await settle();
 assert.ok(calls.some(c=>c.url==='/api/bank-statements/reviews'&&c.company==='3'));
 assert.doesNotMatch(text(view.container),/Synthetic account (ZUMA|UZGERMED)|Фактические поступления, расходы и переводы/);
 assert.ok(find(view.container,n=>n.tag==='button'&&n.props['aria-label']==='Справка'));
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n).trim()==='Справка'),undefined);
 assert.equal(find(view.container,n=>n.tag==='button'&&n.props['aria-label']==='Обновить данные'),undefined);
 assert.doesNotMatch(text(view.container),/Сверка и отчёты по выпискам|Дополнительные действия/);
 const tools=find(view.container,n=>n.tag==='details' && n.props.class==='bank-tools');
 assert.ok(tools && !tools.open);
 find(view.container,n=>n.tag==='button' && n.props['aria-label']==='Справка').props.onClick();await settle();
 const openTools=find(view.container,n=>n.tag==='button' && text(n).trim()==='История и сверка выписок');
 await openTools.props.onClick();await settle();
 assert.equal(view.state.helpOpen,false);
 assert.equal(tools.open,true);
 tools.open=false;
 // The single account has no caption. Verify the actual preview target after switching company.
 const file=find(view.container,n=>n.tag==='input'&&n.props?.type==='file');
 await file.props.onChange({target:{files:[{name:'synthetic.xlsx',size:30}],value:'file'}});await settle();
 const previews=calls.filter(c=>c.url.startsWith('/api/bank-statements/preview'));
 assert.deepEqual(previews,[{url:'/api/bank-statements/preview?account_id=22&currency=UZS',company:'3'}]);
});

test('sales overview does not fetch or show bank statement totals',async t=>{
 const calls=[];const sales={...user,role:'sales',company_role:'sales',permissions:['overview','calendar','receipts'],sections:null};
 const {view}=await fixture(t,async(url,options)=>{calls.push(url);return {ok:true,status:200,json:async()=>({})}},bankApp);
 calls.length=0;Object.assign(view.state,{user:sales,boot:{...bootstrapBody(sales),accounts:[{id:1,currency:'UZS',kind:'bank',unreconciled_statements:1}]},page:'home'});await settle();
 assert.equal(calls.filter(url=>url.startsWith('/api/bank-statements')).length,0);assert.doesNotMatch(text(view.container),/Банковская выписка за день|Остаток сайта не сверен/);
});

test('the bank card headlines the statement and compares accounting at the statement date',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>[]}),bankApp);
 const bank={id:21,name:'Test bank',kind:'bank',currency:'UZS',opening:'10.00',opening_date:'2026-10-01',balance:'75.12',
   statement_balance:{id:3,date:'2026-10-20',status:'preview',closing:'0.00',book_closing:'25.25',difference:'-25.25'}};
 Object.assign(view.state,{page:'accounts',rows:[bank]});await settle();
 const content=text(view.container);
 assert.match(content,/По выписке на/);assert.match(content,/Выписка № 3 · Черновик/);
 // 2.47.0: the card shows the bank figure and what waits; no «банк минус учёт».
 assert.doesNotMatch(content,/банк минус учёт|По учёту на ту же дату/);
 Object.assign(view.state,{rows:[{...bank,bank_pending_debits:'25.25'}]});await settle();
 assert.match(text(view.container),/Ждут разбора \(банк уже списал\).*25,25/s);
 assert.equal(text(find(view.container,n=>String(n.props?.class||'').includes('ac-v num'))),'0UZS');
 view.state.rows=[{...bank,statement_balance:null}];await settle();
 assert.match(text(view.container),/Остаток по учёту/);assert.doesNotMatch(text(view.container),/По выписке на/);
});

test('accepted bank statement refreshes ledger independently after bootstrap fails and removes stale balances',async t=>{
 const calls=[],accountant={...user,role:'accountant',permissions:['view','ledger','pay_bank']};
 const {view}=await fixture(t,async url=>{calls.push(url);if(url==='/api/bootstrap')return {ok:false,status:503,json:async()=>({detail:'offline'})};if(url.startsWith('/api/ledger?'))return {ok:true,status:200,json:async()=>({items:[{id:999,kind:'in',date:'2026-10-10',currency:'UZS',amount:'42',reference:'NEW'}],total:1})};return {ok:true,status:200,json:async()=>({items:[]})}},bankApp);
 Object.assign(view.state,{user:accountant,boot:{...bootstrapBody(accountant),accounts:[{id:21,name:'Old balance',kind:'bank',currency:'UZS'}]},page:'ledger',rows:[{id:2,reference:'STALE'}]});await settle();await view.state.bankStatementsChanged();await settle();
 assert.ok(calls.includes('/api/bootstrap'));assert.ok(calls.some(url=>url.startsWith('/api/ledger?')));assert.equal(view.state.boot.accounts.length,0);assert.equal(view.state.rows[0].reference,'NEW');assert.match(text(view.container),/Изменения выписки сохранены/);assert.match(text(view.container),/повторно подтверждать выписку не нужно/);
});

test('a confirmed payment date retains the draft account during refresh and reloads the daily balance',async t=>{
 const waiting=deferred(),finance={...user,role:'finance',permissions:['view','ledger','write']};
 const account={id:21,name:'Bank',kind:'bank',currency:'UZS'};
 const {view}=await fixture(t,async url=>url==='/api/bootstrap'?waiting.promise:{ok:true,status:200,json:async()=>({items:[],total:0})},bankApp);
 Object.assign(view.state,{user:finance,page:'ledger',boot:{...bootstrapBody(finance),accounts:[account]}});
 await settle();
 const revision=view.state.homeRefresh;
 const pending=view.state.bankStatementsChanged('payment-date');
 await settle();
 assert.equal(view.state.boot.accounts[0]?.id,account.id);
 waiting.resolve({ok:true,status:200,json:async()=>({...bootstrapBody(finance),accounts:[account]})});
 await pending;await settle();
 assert.equal(view.state.boot.accounts[0]?.id,account.id);
 assert.equal(view.state.homeRefresh,revision+1);
});

test('a failed statement ledger refresh clears stale operations while retaining refreshed accounts',async t=>{
 const accountant={...user,role:'accountant',permissions:['view','ledger','pay_bank']};
 const {view}=await fixture(t,async url=>url==='/api/bootstrap'?{ok:true,status:200,json:async()=>({...bootstrapBody(accountant),accounts:[{id:21,name:'Fresh bank',kind:'bank',currency:'UZS'}]})}:url.startsWith('/api/ledger?')?{ok:false,status:503,json:async()=>({detail:'offline'})}:{ok:true,status:200,json:async()=>({items:[]})},bankApp);
 Object.assign(view.state,{user:accountant,page:'ledger',rows:[{id:2,reference:'STALE'}]});await settle();await view.state.bankStatementsChanged();await settle();assert.equal(view.state.rows.length,0);assert.equal(view.state.boot.accounts[0].name,'Fresh bank');assert.match(text(view.container),/Изменения выписки сохранены/);
});

test('late statement refresh does not overwrite a different company',async t=>{
 const waiting=deferred(),accountant={...user,role:'accountant',permissions:['view','ledger','pay_bank']},calls=[];
 const {view}=await fixture(t,async url=>{calls.push(url);if(url==='/api/bootstrap')return waiting.promise;return {ok:true,status:200,json:async()=>({items:[],total:0})}},bankApp);
 Object.assign(view.state,{user:accountant,page:'ledger',boot:{...bootstrapBody(accountant),accounts:[{id:21,name:'Old company bank',kind:'bank',currency:'UZS'}]}});await settle();const pending=view.state.bankStatementsChanged();await settle();view.state.companyId=3;view.state.boot={...bootstrapBody(accountant),accounts:[{id:22,name:'New company bank',kind:'bank',currency:'UZS'}]};view.state.rows=[{id:12,reference:'NEW COMPANY'}];
 waiting.resolve({ok:true,status:200,json:async()=>({...bootstrapBody(accountant),accounts:[{id:21,name:'Wrong company bank',kind:'bank',currency:'UZS'}]})});await pending;await settle();
 assert.equal(view.state.boot.accounts[0].name,'New company bank');assert.equal(view.state.rows[0].reference,'NEW COMPANY');assert.doesNotMatch(text(view.container),/Изменения выписки сохранены/);
});


test('hidden Operations rejects navigation and never loads statement reviews',async t=>{
 const calls=[];const restricted={...user,role:'accountant',company_role:'accountant',permissions:['view','ledger','pay_bank'],sections:{ledger:'hidden',home:'view'}};
 const {view}=await fixture(t,async(url)=>{calls.push(url);return {ok:true,status:200,json:async()=>url.includes('/daily?')?{date:'2026-10-10',currency:'UZS',accounts:[],available:false}:{items:[],total:0}}},bankApp);
 Object.assign(view.state,{user:restricted,boot:bootstrapBody(restricted),page:'home'});await settle();
 await view.state.go('ledger');await settle();assert.equal(view.state.page,'home');assert.ok(!calls.some(url=>url==='/api/bank-statements/reviews'));assert.doesNotMatch(text(view.container),/Операции для проверки бухгалтера/);
});

test('statement deletion controls are shown only to holding administrators',async t=>{
 const calls=[];const {view}=await fixture(t,async url=>{calls.push(url);return {ok:true,status:200,json:async()=>({items:[]})}},bankApp);
 const accountant={...user,role:'accountant',company_role:'accountant',permissions:['view','ledger','pay_bank']};
 Object.assign(view.state,{user:accountant,page:'ledger'});await settle();assert.doesNotMatch(text(view.container),/Удаление выписки администратором/);assert.equal(calls.some(url=>url.includes('/admin/batches')),false);
 view.state.user={...accountant,holding_role:'admin',role:'admin',permissions:['view','ledger','write','pay_bank']};await settle();assert.match(text(view.container),/Удаление выписки администратором/);assert.ok(calls.some(url=>url.includes('/admin/batches')));
});

test('bank exception resolution is visible only for a holding admin with editable ledger and both selected-company payment and write rights',async t=>{
 const resolution=await compileComponent(new URL('../src/BankStatementResolution.vue',import.meta.url));
 const statements=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url),{'./BankStatementResolution.vue':resolution});
 const app=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./BankStatements.vue':statements});
 const calls=[],row={id:31,batch_id:7,account_id:21,date:'2026-10-10',direction:'out',amount:'50.00',currency:'UZS',status:'review',document_number:'SYNTHETIC-31'};
 const {view}=await fixture(t,async(url,options)=>{calls.push([url,options]);return {ok:true,status:200,json:async()=>url==='/api/bank-statements/reviews'?{items:[row]}:{items:[]}};},app);
 const full={...user,role:'accountant',company_role:'accountant',permissions:['view','ledger','pay_bank','write']};
 Object.assign(view.state,{page:'ledger',user:full,boot:bootstrapBody(full)});await settle();
 const action=()=>find(view.container,node=>node.tag==='button'&&text(node)==='Разобрать спорную строку');
 assert.equal(action(),undefined);assert.ok(find(view.container,node=>node.tag==='button'&&text(node)==='Найти заявку для сопоставления'));
 view.state.user={...full,holding_role:'admin',permissions:['view','ledger','pay_bank']};await settle();assert.equal(action(),undefined);
 view.state.user={...full,holding_role:'admin',sections:{ledger:'view'}};await settle();assert.equal(action(),undefined);
 view.state.user={...full,holding_role:'founder'};await settle();assert.equal(action(),undefined);
 view.state.user={...full,holding_role:'admin',sections:{ledger:'edit'}};await settle();assert.ok(action());
 view.state.user={...full,holding_role:'admin',permissions:['view','ledger','write']};await settle();assert.equal(action(),undefined);
 assert.ok(calls.every(([,options])=>!options.method||options.method==='GET'));assert.equal(calls.some(([url])=>url.includes('/historical-')||url.includes('/distinct-income/')),false);
});

test('holding admin without payment rights can link existing bank facts only with editable ledger',async t=>{
 const resolution=await compileComponent(new URL('../src/BankStatementResolution.vue',import.meta.url));
 const statements=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url),{'./BankStatementResolution.vue':resolution});
 const app=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./BankStatements.vue':statements});
 const calls=[],rows=[{id:31,status:'ambiguous_duplicate',date:'2026-10-10',direction:'out',amount:'50.00',currency:'UZS'},{id:32,status:'review',date:'2026-10-10',direction:'out',amount:'10.00',currency:'UZS'}];
 const {view}=await fixture(t,async(url,options)=>{calls.push([url,options]);return {ok:true,status:200,json:async()=>url==='/api/bank-statements/reviews'?{items:rows}:{items:[],total:0}};},app);
 const admin={...user,role:'admin',holding_role:'admin',company_role:null,permissions:['view','ledger','write'],sections:{ledger:'edit'}};
 Object.assign(view.state,{page:'ledger',user:admin,boot:bootstrapBody(admin)});await settle();
 const duplicate=()=>find(view.container,n=>n.tag==='button'&&text(n)==='Найти ранее проведённую операцию'),transfer=()=>find(view.container,n=>n.tag==='button'&&text(n)==='Найти оформленный перевод');
 assert.ok(duplicate());assert.ok(transfer());assert.doesNotMatch(text(view.container),/Найти заявку для сопоставления|Разобрать спорную строку/);
 const child=mountedComponent(view.app._instance.subTree,statements);assert.ok(child);assert.equal(child.props.canReview,false);assert.equal(child.props.canResolveExceptions,false);assert.equal(child.props.canLinkExistingBankFacts,true);
 view.state.user={...admin,sections:{ledger:'view'}};await settle();assert.equal(duplicate(),undefined);assert.equal(transfer(),undefined);
 view.state.user={...admin,permissions:['view','ledger']};await settle();assert.equal(duplicate(),undefined);assert.equal(transfer(),undefined);
 view.state.user={...admin,role:'director',holding_role:null,company_role:'director'};await settle();assert.equal(duplicate(),undefined);assert.equal(transfer(),undefined);
 view.state.user={...admin,role:'founder',holding_role:'founder'};await settle();assert.equal(duplicate(),undefined);assert.equal(transfer(),undefined);
 view.state.user=admin;await settle();assert.ok(duplicate());assert.ok(transfer());assert.doesNotMatch(text(view.container),/Найти заявку для сопоставления|Разобрать спорную строку/);assert.ok(calls.every(([,options])=>!options.method||options.method==='GET'));
});

test('statement link opens actual Cash Flow in the statement currency and month range',async t=>{
 const calls=[];const director={...user,role:'director',permissions:['view','ledger','export']};
 const {view}=await fixture(t,async(url,options)=>{calls.push({url,company:options.headers['X-Company-ID']});return {ok:true,status:200,json:async()=>url.startsWith('/api/report?')?{currency:'USD',year:2026,company_id:2,scenario:'A',as_of:'2026-06-20'}:{items:[],total:0}}},bankApp);
 Object.assign(view.state,{user:director,page:'ledger',boot:bootstrapBody(director),cashFlowBasis:'osv',currency:'UZS'});await settle();
 await view.state.openStatementCashFlow({currency:'USD',period_from:'2026-05-10',period_to:'2026-06-20'});await settle();
 assert.equal(view.state.page,'report');assert.equal(view.state.cashFlowBasis,'operations');assert.equal(view.state.currency,'USD');assert.equal(view.state.year,2026);assert.equal(view.state.reportAsOf,'2026-06-20');assert.equal(view.state.reportSelection.start,5);assert.equal(view.state.reportSelection.end,6);assert.equal(view.state.reportSelection.period,'custom');assert.ok(calls.some(c=>c.url.includes('currency=USD')&&c.url.includes('as_of=2026-06-20')&&c.company==='2'));
});

test('a saved statement history opens Cash Flow with that statement period and currency',async t=>{
 const history=await compileComponent(new URL('../src/BankStatementHistory.vue',import.meta.url));
 const bank=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url),{'./BankStatementHistory.vue':history});
 const app=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./OperationProgress.vue':progressComponent,'./PeriodFilter.vue':periodComponent,'./BankStatements.vue':bank});
 const account={id:21,name:'Synthetic bank',currency:'USD',kind:'bank'},item={id:9,filename:'synthetic.xls',account,period_from:'2026-05-10',period_to:'2026-06-20',credit_total:'100.00',debit_total:'25.00'};
 const detail={...item,status:'committed',statement:{period_from:item.period_from,period_to:item.period_to},rows:[]},calls=[];
 const director={...user,role:'director',permissions:['view','ledger','export','import']};
 const {view}=await fixture(t,async(url,opts)=>{calls.push({url,method:opts.method||'GET'});return {ok:true,status:200,json:async()=>url.includes('/history?')?{page:1,has_more:false,items:[item]}:url.endsWith('/history/9')?detail:url.startsWith('/api/report?')?{currency:'USD',year:2026,company_id:2,scenario:'A',as_of:'2026-06-20'}:{items:[],total:0}}},app);
 Object.assign(view.state,{user:director,boot:{...bootstrapBody(director),accounts:[account]},page:'ledger',currency:'UZS'});await settle();
 const child=mountedComponent(view.app._instance.subTree,history);assert.ok(child);await child.setupState.toggle();await child.setupState.openDetail(item);await settle();
 child.setupState.openCashFlow();await settle();assert.equal(view.state.page,'report');assert.equal(view.state.currency,'USD');assert.equal(view.state.reportAsOf,'2026-06-20');assert.deepEqual([view.state.reportSelection.start,view.state.reportSelection.end],[5,6]);assert.equal(calls.some(c=>c.method!=='GET'),false);
});

test('accountant with read-only ledger can view history but cannot upload or post a statement',async t=>{
 const history=await compileComponent(new URL('../src/BankStatementHistory.vue',import.meta.url));
 const bank=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url),{'./BankStatementHistory.vue':history});
 const app=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./OperationProgress.vue':progressComponent,'./PeriodFilter.vue':periodComponent,'./BankStatements.vue':bank});
 const accountant={...user,role:'accountant',company_role:'accountant',permissions:['ledger','pay_bank'],sections:{ledger:'view'}};const calls=[];
 const {view}=await fixture(t,async(url,opts)=>{calls.push({url,method:opts.method||'GET'});return {ok:true,status:200,json:async()=>url.includes('/history?')?{page:1,has_more:false,items:[]}:{items:[],total:0}}},app);
 Object.assign(view.state,{user:accountant,page:'ledger',boot:bootstrapBody(accountant)});await settle();const child=mountedComponent(view.app._instance.subTree,history);assert.ok(child);assert.match(text(view.container),/История банковских выписок/);assert.equal(find(view.container,n=>n.tag==='input'&&n.props?.type==='file'),undefined);
 await child.setupState.toggle();await settle();assert.ok(calls.some(c=>c.url.includes('/history?')));assert.equal(calls.some(c=>c.method!=='GET'),false);
});

test('accepted saved statement clears cached Cash Flow before returning to the same report, including delayed and failed reads',async t=>{
 const reportComponent=await compileComponent(new URL('../src/CashFlowReport.vue',import.meta.url));
 const app=await compileComponent(new URL('../src/App.vue',import.meta.url),{'./OperationProgress.vue':progressComponent,'./PeriodFilter.vue':periodComponent,'./BankStatements.vue':bankStatementsComponent,'./CashFlowReport.vue':reportComponent});
 const accountant={...user,role:'accountant',company_role:'accountant',permissions:['view','ledger','pay_bank','export']};
 const account={id:21,name:'Synthetic bank',kind:'bank',currency:'UZS'};
 const postingSummary=readyPostingSummary({credit:'30.00',debit:'0.00',opening:'100.00',closing:'130.00',count:1});
 const preview={opening_matches:true,posting_summary:postingSummary,id:7,status:'preview',preview_token:'saved-synthetic',full_reconciliation:true,account,
  statement:{account_number:'SYNTHETIC',ready:true,balance_matches:true,declared_totals_match:true,credit_total:'30.00',debit_total:'0.00',opening_balance:'100.00',closing_balance:'130.00',period_from:'2026-10-10',period_to:'2026-10-10'},rows:[]};
 const report=(label,amount)=>{const zero=()=>Array(12).fill('0.00'),empty=()=>Array(12).fill(null),values=zero();values[9]=amount;return {
  company_id:2,currency:'UZS',year:2026,scenario:'A',as_of:'2026-10-10',notes:{},
  rows:[{key:'9:in',category_id:9,category:label,kind:'in',activity:'operating',values,plan:empty()}],groups:[{activity:'operating',name:'Операционная деятельность',values,plan:empty()}],
  totals:values,plan_totals:empty(),opening:zero(),closing:values,opening_adjustments:zero(),plan_opening:empty(),plan_closing:empty(),plan_versions:Array(12).fill(1),plan_opening_input:empty()};};
 for(const fail of [false,true]){
  const waiting=deferred(),calls=[];
  const {view,cleanup}=await fixture(t,async(url,options)=>{calls.push({url,method:options.method||'GET'});
   if(url==='/api/bootstrap')return {ok:true,status:200,json:async()=>({...bootstrapBody(accountant),accounts:[account]})};
   if(url==='/api/bank-statements/settings')return {ok:true,status:200,json:async()=>({fee_category_id:null})};
   if(url.endsWith('/resume'))return {ok:true,status:200,json:async()=>preview};
   if(url.endsWith('/commit'))return {ok:true,status:200,json:async()=>({id:7,status:'committed',auto_paid:0,linked_paid:0,review:0,auto_income:1,full_reconciliation:true})};
   if(url.startsWith('/api/report?'))return waiting.promise;
   return {ok:true,status:200,json:async()=>({items:[],total:0})};
  },app);
  Object.assign(view.state,{user:accountant,boot:{...bootstrapBody(accountant),accounts:[account]},page:'report',currency:'UZS',year:2026,reportAsOf:'2026-10-10',cashFlowBasis:'operations',report:report('STALE-SYNTHETIC-FACT','10.00')});await settle();
  assert.match(text(view.container),/STALE-SYNTHETIC-FACT/);
  await view.state.go('ledger');await settle();
  const child=mountedComponent(view.app._instance.subTree,bankStatementsComponent);assert.ok(child);
  await child.setupState.resumeSaved({id:7,status:'preview',account});await settle();await (child.setupState.accountConfirmed=true,child.setupState.postStatement());await settle();
  const opening=view.state.go('report');await settle();
  assert.equal(mountedComponent(view.app._instance.subTree,reportComponent),null);assert.doesNotMatch(text(view.container),/STALE-SYNTHETIC-FACT/);
  waiting.resolve(fail?{ok:false,status:503,json:async()=>({detail:'Synthetic report unavailable'})}:{ok:true,status:200,json:async()=>report('FRESH-SYNTHETIC-FACT','40.00')});
  await opening;await settle();
  assert.doesNotMatch(text(view.container),/STALE-SYNTHETIC-FACT/);assert.equal(calls.filter(call=>call.url.endsWith('/commit')).length,1);
  if(fail){assert.equal(mountedComponent(view.app._instance.subTree,reportComponent),null);assert.match(text(view.container),/Synthetic report unavailable/);}
  else assert.match(text(view.container),/FRESH-SYNTHETIC-FACT/);
  cleanup();
 }
});

test('operations Cash Flow warns about an unreconciled bank in the selected currency without applying the warning to OSV',async t=>{
 const {view}=await fixture(t,async()=>({ok:true,status:200,json:async()=>({})}));
 Object.assign(view.state,{page:'report',cashFlowBasis:'operations',currency:'UZS',boot:{...bootstrapBody(),accounts:[{id:1,kind:'bank',currency:'UZS',unreconciled_statements:1},{id:2,kind:'cash',currency:'USD',unreconciled_statements:1}]}});await settle();
 assert.match(text(view.container),/Факт Cash Flow включает только проведённые операции/);assert.match(text(view.container),/остаток сайта ещё не подтверждает полную сверку с банком/);
 view.state.currency='USD';await settle();assert.doesNotMatch(text(view.container),/Часть банковских строк остаётся на проверке/);
 view.state.currency='UZS';view.state.cashFlowBasis='osv';await settle();assert.doesNotMatch(text(view.container),/Часть банковских строк остаётся на проверке/);
 view.state.cashFlowBasis='operations';view.state.boot.accounts[0].unreconciled_statements=0;await settle();assert.doesNotMatch(text(view.container),/Часть банковских строк остаётся на проверке/);
});


test('request scroll ignores stale company results, prevents concurrent loads and removes duplicates',async t=>{
 const pending=deferred();let calls=0;
 const {view}=await fixture(t,async(url)=>{calls++;return {ok:true,status:200,json:async()=>pending.promise};});
 Object.assign(view.state,{page:'requests',currency:'UZS',rows:[{id:1}],listTotal:40,listPage:1});await settle();
 view.state.requestListKey=view.state.requestsKey();
 const first=view.state.loadMoreRequests();await view.state.loadMoreRequests();assert.equal(calls,1);
 view.state.companyId=3;pending.resolve({items:[{id:2}],total:40});await first;assert.deepEqual(view.state.rows,[{id:1}]);assert.equal(view.state.moreRequestsBusy,false);
 view.state.companyId=2;view.state.requestListKey=view.state.requestsKey();
 globalThis.fetch=async()=>({ok:true,status:200,json:async()=>({items:[{id:1},{id:2},{id:2},{id:3}],total:40})});
 await view.state.loadMoreRequests();assert.deepEqual(view.state.rows.map(r=>r.id),[1,2,3]);assert.equal(view.state.listPage,2);
});

test('request scroll retains rows on failure, retries the same page and refresh resets the list',async t=>{
 const pages=[];let fail=true;
 const {view}=await fixture(t,async url=>{pages.push(new URL(url,'https://isolated.test').searchParams.get('page'));return fail?{ok:false,status:500,json:async()=>({detail:'Synthetic failure'})}:{ok:true,status:200,json:async()=>({items:[{id:2}],total:20})};});
 Object.assign(view.state,{page:'requests',currency:'UZS',rows:[{id:1}],listTotal:20,listPage:1});await settle();view.state.requestListKey=view.state.requestsKey();
 await view.state.loadMoreRequests();assert.equal(view.state.listPage,1);assert.deepEqual(view.state.rows,[{id:1}]);assert.ok(view.state.moreRequestsError);
 fail=false;await view.state.loadMoreRequests();assert.deepEqual(pages,['2','2']);assert.deepEqual(view.state.rows.map(r=>r.id),[1,2]);
 await view.state.load();assert.equal(pages.at(-1),'1');assert.equal(view.state.listPage,1);assert.deepEqual(view.state.rows,[{id:2}]);
});

test('request amounts start matching digits at two and switch to exact on decimals',async t=>{
 const calls=[];
 const {view}=await fixture(t,async url=>{
  const params=new URL(url,'https://isolated.test').searchParams;calls.push(params);
  return {ok:true,status:200,json:async()=>({items:[],total:22})};
 });
 t.mock.timers.enable({apis:['setTimeout']});
 Object.assign(view.state,{page:'requests',currency:'UZS',requestArchive:'active',search:'vendor',listPage:3});await settle();
 const input=find(view.container,n=>n.tag==='input'&&n.props['aria-label']==='Сумма заявки, UZS');
 const type=async value=>{
  input.props.onInput({target:{value,selectionStart:value.length}});
  t.mock.timers.tick(300);await settle();
  return calls.at(-1);
 };
 await type('2');
 assert.equal(calls.length,0);assert.equal(view.state.listPage,3);
 const first=await type('25');
 await view.state.loadMoreRequests();
 assert.equal(first.get('page'),'1');assert.equal(calls.at(-1).get('page'),'2');
 for(const params of [first,calls.at(-1)]){
  assert.equal(params.get('amount_digits'),'25');assert.equal(params.has('amount'),false);
  assert.equal(params.get('q'),'vendor');assert.equal(params.get('archive'),'active');
 }
 assert.equal((await type('25 000')).get('amount_digits'),'25000');
 assert.equal((await type('25 000,')).get('amount'),'25000.0');
 const exact=await type('25 000,00');
 assert.equal(exact.get('amount'),'25000.00');assert.equal(exact.has('amount_digits'),false);
 assert.equal((await type('05')).get('amount_digits'),'05');
 const erased=await type('0');
 assert.equal(erased.has('amount_digits')||erased.has('amount'),false);
 await type('55');
 find(view.container,n=>n.tag==='button'&&n.props['aria-label']==='Очистить сумму').props.onClick();
 t.mock.timers.tick(300);await settle();
 assert.equal(calls.at(-1).has('amount_digits')||calls.at(-1).has('amount'),false);
});

test('exact request amount combines with other filters on every page and clears independently',async t=>{
 const calls=[];
 const {view}=await fixture(t,async url=>{
  const params=new URL(url,'https://isolated.test').searchParams;calls.push(params);
  return {ok:true,status:200,json:async()=>({items:[],total:params.get('amount')==='0.00'?0:22})};
 });
 t.mock.timers.enable({apis:['setTimeout']});
 Object.assign(view.state,{page:'requests',currency:'UZS',search:'supplier',requestStatus:'paid',requestArchive:'archived',
  dateFrom:'2026-10-01',dateTo:'2026-10-31',listPage:4});await settle();
 const input=find(view.container,n=>n.tag==='input'&&n.props['aria-label']==='Сумма заявки, UZS');
 const type=value=>input.props.onInput({target:{value,selectionStart:value.length}});
 type('125');t.mock.timers.tick(100);await settle();
 type('12 540,35');t.mock.timers.tick(299);await settle();assert.equal(calls.length,0);
 t.mock.timers.tick(1);await settle();
 assert.equal(input.props.value,'12 540.35');assert.equal(view.state.listTotal,22);
 await view.state.loadMoreRequests();assert.deepEqual(calls.map(p=>p.get('page')),['1','2']);
 for(const params of calls){
  assert.equal(params.get('amount'),'12540.35');assert.equal(params.get('currency'),'UZS');
  assert.equal(params.get('archive'),'archived');assert.equal(params.get('state'),'paid');
  assert.equal(params.get('date_from'),'2026-10-01');assert.equal(params.get('date_to'),'2026-10-31');
  assert.equal(params.get('q'),'supplier');
 }
 await view.state.setCurrency('USD');await settle();
 assert.equal(calls.at(-1).get('currency'),'USD');assert.equal(calls.at(-1).get('amount'),'12540.35');
 assert.equal(calls.at(-1).get('page'),'1');assert.equal(input.props['aria-label'],'Сумма заявки, USD');
 type('0.00');t.mock.timers.tick(300);await settle();
 assert.equal(calls.at(-1).get('amount'),'0.00');assert.match(text(view.container),/Заявок в USD не найдено/);
 find(view.container,n=>n.tag==='button'&&n.props['aria-label']==='Очистить сумму').props.onClick();
 t.mock.timers.tick(300);await settle();
 assert.equal(input.props.value,'');assert.equal(calls.at(-1).has('amount'),false);
 assert.equal(calls.at(-1).get('q'),'supplier');assert.equal(view.state.listTotal,22);
});

test('changing amount discards a late page and an invalid filter never shows earlier matches',async t=>{
 const pending=deferred();
 const {view}=await fixture(t,async url=>{
  const params=new URL(url,'https://isolated.test').searchParams;
  if(params.get('page')==='2')return {ok:true,status:200,json:()=>pending.promise};
  if(params.get('amount')==='5.123')return {ok:false,status:422,json:async()=>({detail:'Введите сумму'})};
  return {ok:true,status:200,json:async()=>({items:[{id:1}],total:20})};
 });
 Object.assign(view.state,{page:'requests',currency:'UZS',requestAmount:'5'});await view.state.load();
 const more=view.state.loadMoreRequests();
 view.state.requestAmount='5.123';await view.state.load();
 pending.resolve({items:[{id:2}],total:20});await more;await settle();
 assert.deepEqual(view.state.rows,[]);assert.equal(view.state.listTotal,0);
 assert.equal(view.state.error,'Введите сумму');assert.doesNotMatch(text(view.container),/Заявок в (?:UZS|USD|EUR) не найдено/);
});

test('typing in request and operation search sends only the final debounced query',async t=>{
 const calls=[];
 const {view}=await fixture(t,async url=>{calls.push(url);return {ok:true,status:200,json:async()=>({items:[],total:0})};});
 t.mock.timers.enable({apis:['setTimeout']});
 view.state.user={...user,permissions:['view','ledger','request']};
 for(const [page,label] of [['requests','Поиск заявки'],['ledger','Поиск операции']]){
  Object.assign(view.state,{page,currency:'UZS',search:'',listPage:4});await settle();calls.length=0;
  const input=find(view.container,node=>node.tag==='input'&&node.props['aria-label']===label);
  const type=value=>{input.props['onUpdate:modelValue'](value);input.props.onInput({target:{composing:false}});};
  type('1');t.mock.timers.tick(100);await settle();
  type('166');t.mock.timers.tick(299);await settle();assert.equal(calls.length,0);
  t.mock.timers.tick(1);await settle();assert.equal(calls.length,1);
  const url=new URL(calls[0],'https://isolated.test');
  assert.equal(url.pathname,`/api/${page}`);assert.equal(url.searchParams.get('q'),'166');assert.equal(url.searchParams.get('page'),'1');
  t.mock.timers.tick(400);await settle();assert.equal(calls.length,1);
 }
});

test('navigation and currency reset a search with one list request instead of a second delayed request',async t=>{
 const calls=[];
 const {view}=await fixture(t,async url=>{calls.push(url);return {ok:true,status:200,json:async()=>({items:[],total:0})};});
 t.mock.timers.enable({apis:['setTimeout']});
 view.state.user={...user,permissions:['view','ledger','request']};
 const changes=[
  {run:()=>view.state.go('ledger'),path:'/api/ledger',currency:'UZS'},
  {run:()=>view.state.goWith('requests',{from:'2026-10-01',to:'2026-10-31'}),path:'/api/requests',currency:'UZS'},
  {run:()=>view.state.switchCurrency('USD'),path:'/api/requests',currency:'USD'},
 ];
 for(const change of changes){
  Object.assign(view.state,{page:'requests',currency:'UZS',search:'previous supplier',requestAmount:'85.10'});await settle();calls.length=0;
  await change.run();await settle();
  t.mock.timers.tick(400);await settle();assert.equal(calls.length,1,calls);
  const url=new URL(calls[0],'https://isolated.test');
  assert.equal(url.pathname,change.path);assert.equal(url.searchParams.get('currency'),change.currency);assert.equal(url.searchParams.get('q'),'');
  assert.equal(view.state.requestAmount,'');assert.equal(url.searchParams.has('amount'),false);
 }
});

test('explicit filters cancel pending search reads and a changed company discards a queued search',async t=>{
 const calls=[];
 const {view}=await fixture(t,async url=>{calls.push(url);return {ok:true,status:200,json:async()=>({items:[],total:0})};});
 t.mock.timers.enable({apis:['setTimeout']});
 Object.assign(view.state,{page:'requests',currency:'UZS',user:{...user,permissions:['view','ledger','request']}});await settle();
 const type=value=>{
  const input=find(view.container,node=>node.tag==='input'&&node.props['aria-label']==='Поиск заявки');
  input.props['onUpdate:modelValue'](value);input.props.onInput({target:{composing:false}});
 };
 type('166');t.mock.timers.tick(100);await settle();
 await view.state.applyPeriod({from:'2026-10-01',to:'2026-10-31'});await settle();
 t.mock.timers.tick(400);await settle();assert.equal(calls.length,1);
 assert.equal(new URL(calls[0],'https://isolated.test').searchParams.get('date_from'),'2026-10-01');
 calls.length=0;type('167');view.state.requestStatus='approved';await view.state.load();await settle();
 t.mock.timers.tick(400);await settle();assert.equal(calls.length,1);
 assert.equal(new URL(calls[0],'https://isolated.test').searchParams.get('state'),'approved');
 calls.length=0;type('168');view.state.companyId=3;await settle();
 t.mock.timers.tick(400);await settle();assert.equal(calls.length,0,'old company search must not run in the next company');
});
