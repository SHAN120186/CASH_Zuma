import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readyPostingSummary} from './helpers/bankPreview.js';
import {compileComponent,mount,settle,text,all,find} from './helpers/mountVue.js';
import {lang,setLang} from '../src/i18n/index.js';

const component=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url));
const expenseComponent=await compileComponent(new URL('../src/BankStatementExpenses.vue',import.meta.url));
const withExpenses=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url),{'./BankStatementExpenses.vue':expenseComponent});
const daily=await compileComponent(new URL('../src/overview/BankStatementDaily.vue',import.meta.url));
const overview=await compileComponent(new URL('../src/overview/OverviewPage.vue',import.meta.url));
const accounts=[{id:21,name:'Synthetic bank',kind:'bank',currency:'UZS'}, {id:22,name:'Synthetic cash',kind:'cash',currency:'UZS'}];
const postingSummary=readyPostingSummary({credit:'10.00',debit:'20.00',opening:'100.00',closing:'90.00',count:1});
const statement={opening_matches:true,posting_summary:postingSummary,id:7,status:'preview',preview_token:'snapshot-7',full_reconciliation:true,account:{id:21,name:'Synthetic bank',currency:'UZS'},statement:{account_number:'TEST-BANK-21',ready:true,period_from:'2026-10-30',period_to:'2026-10-30',opening_balance:'100.00',closing_balance:'90.00',credit_total:'10.00',debit_total:'20.00',balance_matches:true,declared_totals_match:true},rows:[{id:1,date:'2026-10-30',document_number:'D1',correspondent_name:'Synthetic',correspondent_inn:'123456789',purpose:'Synthetic payment',direction:'out',amount:'20.00',status:'auto_pay_candidate',request_id:9}]};
const file={name:'statement.xls',size:100};

test('opening a payment from a request focuses the exact saved debit without posting', async t => {
  const writes=[];
  const api=async (url, options={})=>{
    if (options.method==='POST') {
      writes.push(url);
      assert.equal(url,'/api/bank-statements/7/resume');
      return statement;
    }
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const previous=Object.getOwnPropertyDescriptor(globalThis,'document');
  globalThis.document={activeElement:null};
  t.after(()=>{if(previous) Object.defineProperty(globalThis,'document',previous);else delete globalThis.document;});
  const view=mount(component,{api,companyId:1,accounts,categories:[],canImport:true,canReview:true,canPost:true});
  t.after(()=>view.unmount());
  await settle();
  await view.state.openPaymentSource({batch_id:7,line_id:1,status:'preview'},accounts[0]);
  await settle();
  assert.deepEqual(writes,['/api/bank-statements/7/resume']);
  assert.equal(view.state.pendingOnly,false);
  assert.equal(view.state.draftRowsPanel.open,true);
  assert.equal(globalThis.document.activeElement?.props['data-bank-line'],1);
  assert.equal(globalThis.document.activeElement.scrolled,true);
});

function event(f=file){return {target:{files:[f],value:'file'}}}

test('failed date checks on two upload attempts show the cell and never post a payment',async t=>{
  const previous=lang.value;
  t.after(()=>setLang(previous));
  const writes=[];
  const api=async (url,options={})=>{
    if(options.method==='POST'){
      writes.push(url);
      throw Object.assign(new Error('Неверная дата в банковской выписке. Строка 6 (A6). Укажите дату Excel или текст в формате ДД.ММ.ГГГГ.'),{status:422});
    }
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount);await settle();
  for(const [locale,expected] of [['ru',/Строка 6 \(A6\).*ДД\.ММ\.ГГГГ/],['uz',/6-qator \(A6\).*KK\.OO\.YYYY/]]){
    setLang(locale);
    await view.state.upload(event({name:'synthetic.xlsx',size:1234}),true);await settle();
    assert.match(text(view.container),expected);
    assert.equal(view.state.preview,null);
    assert.equal(view.state.ready,false);
  }
  assert.deepEqual(writes,Array(2).fill('/api/bank-statements/preview?account_id=21&currency=UZS'));
});

test('oversized uploads and drafts clear any confirmed preview and send no file or payment',async t=>{
  const previous=lang.value;
  t.after(()=>setLang(previous));
  const writes=[];
  const api=async (url,options={})=>{
    if(options.method==='POST'){writes.push(url);return statement;}
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount);await settle();
  const limit=5*1024*1024;
  for(const [index,locale,message] of [[0,'ru','Файл больше 5 МБ.'],[1,'uz','Fayl hajmi 5 MB dan katta.']]){
    setLang(locale);
    await view.state.upload(event({name:'limit.xlsx',size:limit}),false);await settle();
    assert.equal(view.state.ready,true);
    view.state.accountConfirmed=true;
    const input=all(view.container,n=>n.tag==='input'&&n.props.type==='file')[index];
    const choice=event({name:'oversized.xlsx',size:limit+1});
    await input.props.onChange(choice);await settle();
    assert.equal(choice.target.value,'');
    assert.ok(text(view.container).includes(message));
    assert.equal(view.state.preview,null);
    assert.equal(view.state.stagedFile,null);
    assert.equal(view.state.accountConfirmed,false);
    assert.equal(view.state.ready,false);
    await view.state.postStatement();
    await view.state.saveStaged();
    assert.deepEqual(writes,['/api/bank-statements/preview?account_id=21&currency=UZS']);
    writes.length=0;
  }
});

test('operations and requests share a compact search and avoid the repeated help text',async t=>{
  const paid=await compileComponent(new URL('../src/requests/StatementPaidRequests.vue',import.meta.url));
  const panel=await compileComponent(new URL('../src/BankStatements.vue',import.meta.url),{
    './requests/StatementPaidRequests.vue':paid,
  });
  const api=async url=>url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  const view=mount(panel,{api,companyId:1,accounts,canImport:true,canPost:true});
  const requests=mount(paid,{api,companyId:1,canView:true});
  t.after(view.unmount);t.after(requests.unmount);await settle();
  const header=find(view.container,n=>n.props?.class==='bank-fields');
  assert.match(text(header),/Загрузить выписку/);
  assert.doesNotMatch(text(header),/Synthetic bank|UZS/);
  const shown=text(view.container);
  assert.match(shown,/Найти оплаченные заявки/);
  assert.doesNotMatch(shown,/Дополнительные действия/);
  assert.ok(!view.state.moreTools.open);
  assert.doesNotMatch(shown,/Форматы XLSX|Проверяются все подтверждённые выписки/);
  assert.doesNotMatch(text(requests.container),/Проверяются все подтверждённые выписки/);
  assert.match(text(requests.container),/Найти оплаченные заявки/);
  assert.match(text(header),/Сохранить черновик/);
  assert.match(find(header,n=>n.tag==='input').props.accept,/\.xlsx/);
});

test('choosing draft never posts a clean file, cancellation does not send the file', async t=>{
  const writes=[];
  const api=async(url,options={})=>{
    if(options.method==='POST') writes.push(url);
    if(url.includes('/preview?')) return statement;
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount); await settle();
  const button=title=>find(view.container,n=>n.tag==='button'&&text(n).trim()===title);
  const input=all(view.container,n=>n.tag==='input'&&n.props.type==='file')[1];
  let opened=0;
  input.click=()=>opened++;
  button('Сохранить черновик').props.onClick();
  assert.equal(opened,1);
  await input.props.onChange(event());await settle();
  assert.match(text(view.container),/Только черновик/);
  button('Отмена').props.onClick();await settle();
  assert.equal(view.state.stagedFile,null);
  assert.deepEqual(writes,[]);
  await input.props.onChange(event());await settle();
  await button('Сохранить').props.onClick();await settle();
  assert.match(text(view.container),/Черновик сохранён/);
  assert.equal(view.state.ready,true);
  assert.equal(button('Провести выписку').props.disabled,true);
  button('Закрыть').props.onClick();await settle();
  assert.equal(view.state.preview,null);
  assert.deepEqual(writes,['/api/bank-statements/preview?account_id=21&currency=UZS']);
});

test('draft-only choice survives a bank selection and cannot post a previous preview', async t=>{
  const writes=[];
  const api=async(url,opts={})=>{
    if(opts.method==='POST') {
      writes.push(url);
      if(url.includes('account_id=21'))return statement;
      throw Object.assign(Error('Выберите банковский счёт для этой выписки.'),{status:409});
    }
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const banks=[...accounts,{...accounts[0],id:23,name:'Other bank'}];
  const view=mount(component,{api,companyId:1,accounts:banks,canImport:true,canPost:true});
  t.after(view.unmount);await settle();
  view.state.stageDraft(event());
  await view.state.saveStaged();await settle();
  assert.equal(view.state.pendingFile.name,file.name);
  await view.state.selectUploadAccount({target:{value:'21'}});await settle();
  assert.equal(view.state.ready,true);
  assert.equal(view.state.preview.id,7);
  view.state.accountConfirmed=true;
  view.state.stageDraft(event({name:'next.xls',size:110}));await settle();
  assert.doesNotMatch(text(view.container),/Провести выписку/);
  await view.state.postStatement();
  assert.deepEqual(writes,['/api/bank-statements/preview','/api/bank-statements/preview?account_id=21&currency=UZS']);
  view.app._instance.props.companyId=2;await settle();
  assert.equal(view.state.stagedFile,null);
  assert.equal(view.state.preview,null);
});

test('an importer without posting rights can cancel before sending the file',async t=>{
  const writes=[];
  const api=async(url,opts={})=>{
    if(opts.method==='POST') writes.push(url);
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:false});
  t.after(view.unmount);await settle();
  await find(view.container,n=>n.tag==='input'&&n.props.type==='file').props.onChange(event());
  await settle();
  assert.equal(view.state.stagedFile.name,file.name);
  find(view.container,n=>n.tag==='button'&&text(n).trim()==='Отмена').props.onClick();
  assert.deepEqual(writes,[]);
});

test('a drive draft does not inherit the direct upload intent', async t=>{
  const writes=[];
  const offer={account_id:21,account_name:accounts[0].name,start:'2026-10-29',end:'2026-10-30',
    digest:'f'.repeat(64),token:'1'.repeat(64),currency:'UZS',closing:'90.00'};
  const api=async(url,opts={})=>{
    if(opts.method==='POST') writes.push(url);
    if(url.endsWith('/settings'))return {fee_category_id:null,drive_enabled:true};
    if(url.endsWith('/drive/next'))return {statement:offer};
    if(url.includes('/drive/preview'))return statement;
    return {items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount);await settle();
  await view.state.loadFromDrive(false);await settle();
  assert.equal(view.state.preview.id,7);
  assert.deepEqual(writes,['/api/bank-statements/drive/preview']);
});

test('a cumulative file shows the verified window and same-day totals without a second import',async t=>{
  const calls=[];
  const api=async (url,options={})=>{
    if(options.method==='POST') calls.push(url);
    if(url.includes('/preview?')) return {...statement,opening_matches:false,
      rows:[{...statement.rows[0],status:'ambiguous_duplicate'}]};
    if(url.endsWith('/extend/preview')) return {
      token:'test',draft_id:7,target_id:3,file_start:'2026-10-01',
      old_period:['2026-10-18','2026-10-28'],new_period:['2026-10-18','2026-10-30'],
      kept_lines:4,new_lines:2,last_day_added:1,opening:'60.00',new_closing:'90.00',
      new_credit_total:'30.00',new_debit_total:'10.00',
      days:[{date:'2026-10-28',added:1,bank:'100.00',book:'70.00',difference:'30.00'}]};
    if(url.endsWith('/extend/commit'))return {target_id:3,added_lines:2,period_to:'2026-10-30'};
    if(url.endsWith('/reprocess/preview'))return {posting_summary:{partial_allowed:true},preview_token:'recheck'};
    if(url.endsWith('/reprocess/commit'))return {posted:2,review:0};
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount);await settle();await view.state.upload(event(),true);await settle();
  const shown=text(view.container);
  assert.match(shown,/Дополнить выписку № 3/);
  assert.match(shown,/Входящий остаток проверен/);
  assert.match(shown,/Остатки по дням до проведения/);
  assert.match(shown,/Объединить и провести проверенные строки/);
  assert.doesNotMatch(shown,/Начальный остаток не совпадает|Отметьте счёт и нажмите/);
  assert.deepEqual(calls,['/api/bank-statements/preview?account_id=21&currency=UZS','/api/bank-statements/7/extend/preview']);
  const merge=find(view.container,n=>n.tag==='button'&&text(n).includes('Объединить и провести'));
  await Promise.all([merge.props.onClick(),merge.props.onClick()]);await settle();
  assert.deepEqual(calls.slice(2),['/api/bank-statements/7/extend/commit',
    '/api/bank-statements/3/reprocess/preview','/api/bank-statements/3/reprocess/commit']);
  assert.match(text(view.container),/Проведено строк: 2/);
});

test('the draft opens only pending rows and can restore all rows without posting', async t => {
  const writes=[];
  const api=async (url,options={})=>{
    if(options.method==='POST') writes.push(url);
    if(url.includes('/preview?')) return {...statement,rows:[
      {...statement.rows[0],id:1,posting_state:'linked'},
      {...statement.rows[0],id:2,status:'review',posting_state:'pending'},
      {...statement.rows[0],id:3,status:'ambiguous_duplicate'},
    ]};
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount);
  await settle();
  await view.state.upload(event());await settle();
  const button=title=>find(view.container,n=>n.tag==='button'&&text(n)===title);
  const visibleLines=()=>all(view.container,n=>n.props?.['data-bank-line']).map(n=>n.props['data-bank-line']);
  assert.match(text(view.container),/Черновик № 7/);
  assert.ok(!view.state.moreTools.open);
  await button('Показать спорные строки (2)').props.onClick();await settle();
  assert.ok(view.state.draftRowsPanel.open);
  assert.deepEqual(visibleLines(),[2,3]);
  button('Показать все строки').props.onClick();await settle();
  assert.deepEqual(visibleLines(),[1,2,3]);
  // 2.47.0: a draft that repeats a confirmed statement is checked for replacement at once (read-only).
  assert.deepEqual(writes.filter(url => !url.endsWith('/extend/preview')),['/api/bank-statements/preview?account_id=21&currency=UZS']);
});

test('the upload button opens the file picker and previews an XLSX without committing', async t => {
  const requests = [];
  const api = async (url, options = {}) => {
    if (options.method === 'POST') {
      requests.push({url, options});
      return statement;
    }
    return url.endsWith('/settings') ? {fee_category_id:null} : {items:[]};
  };
  const view = mount(component, {api, companyId:1, accounts, canImport:true});
  t.after(view.unmount);
  await settle();
  const button = find(view.container, n => n.tag === 'button' && text(n) === 'Загрузить выписку');
  const input = find(view.container, n => n.props?.type === 'file');
  assert.equal(view.state.accountId, '21');
  assert.equal(view.state.currency, 'UZS');
  assert.deepEqual(input.props.accept.split(',').sort(), ['.htm', '.html', '.xls', '.xlsx']);
  assert.equal(button.props.disabled, false);
  let opened = 0;
  input.click = () => opened++;
  button.props.onClick();
  assert.equal(opened, 1);

  const chooseAndSave=async f=>{
    await input.props.onChange(event(f));
    await settle();
    assert.equal(requests.length,0);
    await find(view.container,n=>n.tag==='button'&&text(n)==='Сохранить').props.onClick();
    await settle();
  };
  await chooseAndSave({name:'Test.xlsx.exe', size:100});
  await chooseAndSave({name:'Empty.xlsx', size:0});
  assert.equal(requests.length, 0);
  const workbook = {name:'Учебная выписка.XLSX', size:100};
  await chooseAndSave(workbook);
  assert.equal(requests.length, 1);
  const [{url, options}] = requests;
  assert.equal(url, '/api/bank-statements/preview?account_id=21&currency=UZS');
  assert.equal(options.body, workbook);
  assert.equal(options.headers['X-Filename'], encodeURIComponent(workbook.name));
  assert.match(text(view.container), /Проверка выписки/);
  assert.equal(view.state.ready, false);
});

test('a file uploaded before account selection binds to the server-recognized account',async t=>{
  const accountsWithTwoBanks=[...accounts,{id:23,name:'Second bank',kind:'bank',currency:'USD'}];
  const calls=[];
  const api=async(url,options={})=>{
    calls.push([url,options]);
    if(url.includes('/preview')) return statement;
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts:accountsWithTwoBanks,canImport:true,canPost:true});
  t.after(view.unmount);
  await settle();
  assert.equal(view.state.accountId,'');
  const button=find(view.container,n=>n.tag==='button' && text(n)==='Загрузить выписку');
  assert.equal(button.props.disabled,false);
  await view.state.upload(event());
  await settle();
  const posts=calls.filter(([,options])=>options.method==='POST');
  assert.equal(posts.length,1);
  assert.equal(posts[0][0].split('?')[0],'/api/bank-statements/preview');
  assert.doesNotMatch(posts[0][0],/account_id=|currency=/);
  assert.equal(view.state.accountId,'21');
  assert.equal(view.state.currency,'UZS');
  assert.equal(view.state.preview.id,7);
});

test('an ambiguous account keeps the file for local selection only in its company',async t=>{
  const accountsWithTwoBanks=[...accounts,{id:23,name:'Second bank',kind:'bank',currency:'USD'}];
  const workbook=new File(['synthetic'],'test.xlsx');
  const posts=[];
  const api=async(url,options={})=>{
    if(options.method==='POST') {
      posts.push([url,options.body]);
      if(url.includes('account_id=21')) return statement;
      throw Object.assign(Error('Выберите банковский счёт для этой выписки.'),{status:409});
    }
    return url.endsWith('/settings')?{fee_category_id:null}:{items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts:accountsWithTwoBanks,canImport:true,canPost:true});
  t.after(view.unmount);
  await settle();
  const selectAccount=async()=>{
    view.state.accountId='21';
    await view.state.selectUploadAccount({target:{value:'21'}});
    await settle();
  };
  await view.state.upload(event(workbook));
  await settle();
  assert.match(text(view.container),/Выберите банковский счёт/);
  assert.equal(view.state.preview,null);
  await selectAccount();
  assert.equal(posts.length,2);
  assert.equal(posts[0][1],workbook);
  assert.equal(posts[1][1],workbook);
  assert.match(posts[1][0],/account_id=21&currency=UZS/);
  assert.equal(view.state.preview.id,7);
  view.app._instance.props.companyId=2;
  await settle();
  await view.state.upload(event());
  await settle();
  assert.equal(posts.length,3);
  view.app._instance.props.companyId=3;
  await settle();
  await selectAccount();
  assert.equal(posts.length,3);
  assert.equal(view.state.preview,null);
});

test('statement expense groups keep unclassified debits, fees, transfers and uncertain rows separate',async t=>{
 const lines=[
  {id:1,direction:'out',amount:'1000.10',status:'auto_pay_candidate',request_id:44},
  {id:2,direction:'out',amount:'2000.20',status:'outgoing_candidate',correspondent_name:'Synthetic supplier',correspondent_inn:'123456789'},
  {id:3,direction:'out',amount:'50.05',status:'fee_candidate'},
  {id:4,direction:'out',amount:'70.00',status:'review',reason:'Uncertain debit'},
  {id:5,direction:'out',amount:'80.00',status:'manual_transfer_match'},
  {id:6,direction:'out',amount:'90.00',status:'outgoing_candidate',uncertain:true},
  {id:7,direction:'in',amount:'600.00',status:'income_candidate'},
  {id:8,direction:'out',amount:'25.00',status:'other_matched_candidate'},
 ];
 const api=async url=>url==='/api/bank-statements/settings'?{fee_category_id:null}:url.includes('/preview?')?{...statement,full_reconciliation:false,statement:{...statement.statement,debit_total:'3315.35'},rows:lines.map(r=>({...r,date:'2026-10-30',expense_kind:({1:'request',2:'no_request',3:'bank_fee',4:'unresolved',5:'internal_transfer',6:'unresolved',8:'no_request'})[r.id],expense_existing_operation:r.id===8}))}:{items:[]};
 const view=mount(withExpenses,{api,companyId:1,accounts,canImport:true});t.after(view.unmount);await settle();
 view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.match(text(view.container),/1\s*000,10 UZS/);assert.match(text(view.container),/2\s*025,20 UZS/);assert.match(text(view.container),/50,05 UZS/);
 assert.match(text(view.container),/160 UZS/);assert.match(text(view.container),/3\s*315,35 UZS/);
 assert.match(text(view.container),/Synthetic supplier/);assert.match(text(view.container),/123456789/);
 assert.match(text(view.container),/Остаётся на проверке/);assert.match(text(view.container),/Автоматическая сверка списаний/);
});

test('statement summaries keep exact cents, refuse unsafe totals, and translate labels to Uzbek',async t=>{
 const previous=lang.value;setLang('uz');t.after(()=>setLang(previous));
 const api=async url=>url==='/api/bank-statements/settings'?{fee_category_id:null}:url.includes('/preview?')?{...statement,rows:[
  {id:1,date:'2026-10-30',direction:'out',amount:'90071992547409.90',status:'outgoing_candidate',expense_kind:'no_request'},
  {id:2,date:'2026-10-30',direction:'out',amount:'0.10',status:'outgoing_candidate',expense_kind:'no_request'},
  {id:3,date:'2026-10-30',direction:'out',amount:'1.25',status:'fee_candidate',expense_kind:'bank_fee'},
 ]}:{items:[]};
 const view=mount(withExpenses,{api,companyId:1,accounts,canImport:true});t.after(view.unmount);await settle();
 view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.match(text(view.container),/— UZS/);assert.match(text(view.container),/1,25 UZS/);
 assert.match(text(view.container),/Ariza topilmagan xarajatlar/);assert.match(text(view.container),/Bank komissiyalari/);
});

test('Cash Flow shortcut is only offered when the current user can open the report',async t=>{
 const api=async url=>url==='/api/bank-statements/settings'?{fee_category_id:null}:url.includes('/preview?')?statement:{items:[]};let opened=0;
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canViewCashFlow:false,onCashFlow:()=>{opened++}});t.after(view.unmount);await settle();
 view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.equal(find(view.container,n=>n.tag==='button'&&text(n).includes('Открыть Cash Flow')),undefined);
 view.app._instance.props.canViewCashFlow=true;await settle();
 const button=find(view.container,n=>n.tag==='button'&&text(n).includes('Открыть Cash Flow'));assert.ok(button);button.props.onClick();assert.equal(opened,1);
});

test('one confirmation posts the signed preview for the selected bank account and currency',async t=>{
 const calls=[];
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return statement;if(url.endsWith('/commit'))return {id:7,status:'committed',auto_paid:1,linked_paid:0,review:0,full_reconciliation:true};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();
 assert.equal(view.state.validSelection,true);assert.equal(view.state.bankAccounts.length,1);
 view.state.accountId='21';view.state.currency='USD';await settle();assert.equal(view.state.validSelection,false);
 await view.state.upload(event());assert.equal(calls.filter(([url])=>url.includes('/preview?')).length,0);
 view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.match(calls.find(([url])=>url.includes('/preview?'))[0],/account_id=21&currency=UZS/);
 assert.match(text(view.container),/TEST-BANK-21/);
 assert.equal(view.state.ready,true);
 const confirmations=all(view.container,n=>n.tag==='input'&&n.props?.type==='checkbox');
 assert.equal(confirmations.length,1);
 const confirmation=confirmations[0];
 assert.equal(confirmation.props.disabled,false);
 const post=()=>find(view.container,n=>n.tag==='button'&&text(n)==='Провести выписку');
 assert.equal(post().props.disabled,true);
 await confirmation.props.onChange({target:{checked:false}});
 assert.equal(calls.filter(([url])=>url.endsWith('/commit')).length,0);
 // 2.50.0: the tick confirms the account only; nothing is posted until the button is pressed.
 await confirmation.props.onChange({target:{checked:true}});await settle();
 assert.equal(calls.filter(([url])=>url.endsWith('/commit')).length,0);assert.equal(view.state.preview.id,7);
 assert.equal(post().props.disabled,false);await post().props.onClick();
 await settle();const call=calls.find(([url])=>url.endsWith('/commit'));
 assert.deepEqual(JSON.parse(call[1].body),{confirm_account:true,confirm_currency:true,fee_category_id:null,preview_token:'snapshot-7'});
 assert.match(text(view.container),/Автоматически оплачено: 1/);assert.equal(view.state.preview,null);
});

test('a failed balance or unexpected scope cannot be confirmed, and no automatic action occurs on upload',async t=>{
 let commits=0;
 const api=async(url)=>{if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/reprocess/batches')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return {...statement,statement:{...statement.statement,balance_matches:false}};commits++;return {}};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();
 view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());
 assert.equal(view.state.ready,false);await (view.state.accountConfirmed=true,view.state.postStatement());assert.equal(commits,0);
 assert.match(text(view.container),/не подтверждены/);
});

test('uncertain commit result blocks duplicate submission and old company replies are ignored',async t=>{
 let commits=0,resolvePreview;
 const api=async(url)=>{if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/reprocess/batches')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return new Promise(resolve=>resolvePreview=resolve);commits++;throw Error('network')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();
 view.state.accountId='21';view.state.currency='UZS';await settle();
 const pending=view.state.upload(event());await settle();view.state.currency='USD';await settle();resolvePreview(statement);await pending;await settle();assert.equal(view.state.preview,null);
 view.state.currency='UZS';await settle();const next=view.state.upload(event());await settle();resolvePreview(statement);await next;
 await (view.state.accountConfirmed=true,view.state.postStatement());assert.equal(commits,1);assert.equal(view.state.uncertain,true);
 await (view.state.accountConfirmed=true,view.state.postStatement());assert.equal(commits,1);assert.match(text(view.container),/Ответ о загрузке не получен/);
});

test('accountant review queue remains visible in Uzbek without granting import to a viewer',async t=>{
 const previous=lang.value;setLang('uz');t.after(()=>setLang(previous));let calls=[];
 const view=mount(component,{companyId:1,accounts,canImport:false,api:async url=>{calls.push(url);return {items:[{id:1,date:'2026-10-30',document_number:'D1',correspondent_name:'Synthetic',correspondent_inn:'',purpose:'Synthetic purpose',direction:'out',amount:'1.00',currency:'UZS',status:'review'}]}}});t.after(view.unmount);await settle();
 assert.match(text(view.container),/Buxgalter tekshiradigan operatsiyalar/);assert.match(text(view.container),/Buxgalter tekshirishi kerak/);
 assert.equal(all(view.container,n=>n.tag==='input'&&n.props?.type==='file').length,0);
 await view.state.upload(event());assert.deepEqual(calls,['/api/bank-statements/reviews']);
});

test('daily bank statement totals are separate, scoped by date and currency, and never assume missing data is zero',async t=>{
 const calls=[];
 const view=mount(daily,{companyId:1,currency:'UZS',today:'2026-10-30',api:async url=>{calls.push(url);return {date:'2026-10-30',currency:'UZS',credit_total:'3500459877.85',debit_total:'4801316304.69',accounts:[{account_id:21,name:'Synthetic bank',credit_total:'3500459877.85',debit_total:'4801316304.69'}]}}});t.after(view.unmount);await settle();
 assert.match(calls[0],/date=2026-10-30&currency=UZS/);assert.match(text(view.container),/3\s*500\s*459\s*877,85/);
 assert.match(text(view.container),/Проведённые поступления, комиссии и списания учитываются в остатке и Cash Flow/);
});


test('review classification only records a decision and refreshes the queue',async t=>{
 const calls=[];
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews')return {items:[{id:31,date:'2026-10-30',currency:'UZS',amount:'2',direction:'out',status:'review'}]};if(url.endsWith('/review'))return {};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();
 view.state.reviewActions={31:{classification:'bank_fee',note:'Commission'}};await view.state.saveReview({id:31});await settle();
 const action=calls.find(([url])=>url==='/api/bank-statements/lines/31/review');
 assert.deepEqual(JSON.parse(action[1].body),{classification:'bank_fee',note:'Commission'});
 assert.equal(calls.filter(([url])=>url==='/api/bank-statements/reviews').length,2);
 assert.match(text(view.container),/не создаёт операцию/);
});

test('daily unavailable status is never presented as zero',async t=>{
 const view=mount(daily,{companyId:1,currency:'UZS',today:'2026-10-30',api:async()=>({date:'2026-10-30',currency:'UZS',credit_total:'0',debit_total:'0',accounts:[{account_id:21,name:'Synthetic bank'}],available:false})});t.after(view.unmount);await settle();
 assert.match(text(view.container),/выписка не загружена/);assert.doesNotMatch(text(view.container),/Synthetic bank/);
});


test('statement direction and unready source do not mislead',async t=>{
 const api=async(url)=>url==='/api/bank-statements/reviews'?{items:[]}:{...statement,statement:{...statement.statement,ready:false},rows:[...statement.rows,{id:2,date:'2026-10-30',direction:'in',amount:'10',status:'review'}]};
 const view=mount(component,{api,companyId:1,accounts,canImport:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());
 assert.match(text(view.container),/Списание/);assert.match(text(view.container),/Поступление/);assert.equal(view.state.ready,false);
});
test('daily warns about uncertain duplicates',async t=>{
 const view=mount(daily,{companyId:1,currency:'UZS',today:'2026-10-30',api:async()=>({date:'2026-10-30',currency:'UZS',credit_total:'10',debit_total:'0',accounts:[{account_id:21,name:'Synthetic bank',credit_total:'10',debit_total:'0'}],available:true,uncertain:true})});t.after(view.unmount);await settle();
 assert.match(text(view.container),/Итог выписки требует проверки и может быть неполным/);
});


test('manual matching requires explicit confirmation and meaningful reason',async t=>{
 const calls=[];const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews')return {items:[]};if(url.endsWith('/candidates'))return {items:[{id:42,number:'CF-42',counterparty:'Synthetic',counterparty_inn:'123',amount:'20',date:'2026-10-30',status:'approved',version:3}]};if(url.endsWith('/match'))return {status:'manual_paid'};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();const row={id:31,status:'review',direction:'out',currency:'UZS'};await view.state.findCandidates(row);view.state.matchActions[31].selected='42';view.state.matchActions[31].note='short';view.state.matchActions[31].confirm=true;await view.state.matchRequest(row);assert.equal(calls.filter(([url])=>url.endsWith('/match')).length,0);view.state.matchActions[31].note='Confirmed by document';await view.state.matchRequest(row);assert.deepEqual(JSON.parse(calls.find(([url])=>url.endsWith('/match'))[1].body),{request_id:42,request_version:3,confirm:true,note:'Confirmed by document'});
});


test('uploaded empty day is a valid zero and is not called absent',async t=>{
 const view=mount(daily,{companyId:1,currency:'UZS',today:'2026-10-30',api:async()=>({date:'2026-10-30',currency:'UZS',credit_total:'0.00',debit_total:'0.00',accounts:[],available:true,uncertain:false})});t.after(view.unmount);await settle();assert.doesNotMatch(text(view.container),/выписка не загружена/);assert.match(text(view.container),/0 UZS/);
});



test('importer without payment rights sees automatic payment depends on authorization and checks',async t=>{
 const api=async(url)=>url==='/api/bank-statements/reviews'?{items:[]}:statement;
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canReview:false});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.match(text(view.container),/только при наличии права оплаты и успешном прохождении проверок/);assert.match(text(view.container),/строка останется бухгалтеру на проверку/);
});

test('fee category is company-scoped, explicitly previewed, and opening mismatch is visible',async t=>{
 const calls=[];
 const categories=[{id:4,name:'Synthetic fee',type:'outcome'},{id:5,name:'Old fee',type:'outcome',retired:true},{id:6,name:'Synthetic income',type:'income'},{id:7,name:'Unclassified',type:'outcome',activity:'unclassified'}];
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/reprocess/batches')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:4};if(url.includes('/preview?'))return {...statement,full_reconciliation:false,opening_matches:false,site_opening:'99.00',rows:[{id:2,date:'2026-10-30',amount:'10',direction:'in',status:'income_candidate',category_source:'unclassified'},{id:3,date:'2026-10-30',amount:'1',direction:'out',status:'fee_candidate',category_id:4}]};if(url.endsWith('/commit'))return {id:7,status:'committed',auto_paid:0,linked_paid:0,review:2,full_reconciliation:false};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,categories,canImport:true,canPost:true});t.after(view.unmount);await settle();
 assert.deepEqual(view.state.feeCategories.map(c=>c.id),[4]);assert.equal(view.state.feeCategoryId,'4');
 view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.match(calls.find(([url])=>url.includes('/preview?'))[0],/fee_category_id=4/);
 assert.match(text(view.container),/Начальный остаток не совпадает/);assert.match(text(view.container),/Не распределено/);assert.match(text(view.container),/Synthetic fee/);assert.match(text(view.container),/Остаётся на проверке/);assert.doesNotMatch(text(view.container),/Поступление будет проведено|Комиссия будет проведена/);
 await (view.state.accountConfirmed=true,view.state.postStatement());
 assert.equal(calls.filter(([url])=>url.endsWith('/commit')).length,0);
 assert.equal(view.state.preview.id,7);
});

test('final partial result stays explicit even when the preview was initially complete',async t=>{
 const api=async(url)=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return statement;if(url.endsWith('/commit'))return {id:7,status:'committed',auto_paid:0,linked_paid:0,review:1,auto_income:0,auto_fee:0,full_reconciliation:false};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());
 assert.match(text(view.container),/Все строки готовы к полной сверке/);await (view.state.accountConfirmed=true,view.state.postStatement());await settle();
 assert.match(text(view.container),/Спорные строки остаются на проверке/);assert.match(text(view.container),/полная сверка счёта не завершена/);
});

test('incomplete reconciliation keeps pending candidates honest and reports actual request payments',async t=>{
 const api=async(url)=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return {...statement,full_reconciliation:false,rows:[...statement.rows,{id:2,date:'2026-10-30',direction:'in',amount:'10',status:'income_candidate'},{id:3,date:'2026-10-30',direction:'out',amount:'5',status:'other_matched_candidate'}]};if(url.endsWith('/commit'))return {id:7,status:'committed',auto_paid:1,linked_paid:0,review:2,auto_income:0,auto_fee:0,full_reconciliation:false};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.match(text(view.container),/Точное совпадение с заявкой/);assert.match(text(view.container),/Остаётся на проверке/);assert.doesNotMatch(text(view.container),/Найдена существующая операция/);assert.match(text(view.container),/сервер проведёт доступные проверенные строки/);
 await (view.state.accountConfirmed=true,view.state.postStatement());await settle();
 assert.match(text(view.container),/Автоматически оплачено: 1/);assert.match(text(view.container),/Спорные строки остаются на проверке/);assert.doesNotMatch(text(view.container),/Поступления, комиссии и прочие списания отложены/);
});

test('existing independent bank operations show as links rather than new entries',async t=>{
 const api=async(url)=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return {...statement,rows:[{id:3,date:'2026-10-30',direction:'out',amount:'5',status:'other_matched_candidate'}]};if(url.endsWith('/commit'))return {id:7,status:'committed',auto_paid:0,linked_paid:0,review:0,other_linked:1,full_reconciliation:true};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());
 assert.match(text(view.container),/Найдена существующая операция/);await (view.state.accountConfirmed=true,view.state.postStatement());await settle();
 assert.match(text(view.container),/Других существующих операций связано: 1/);
});

test('a response without a full-reconciliation result cannot be confirmed',async t=>{
 let writes=0;const api=async(url,options={})=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?')){const {full_reconciliation,...old}=statement;return old}if(options.method==='POST')writes++;return {}};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());
 assert.equal(view.state.ready,false);await (view.state.accountConfirmed=true,view.state.postStatement());assert.equal(writes,0);assert.match(text(view.container),/Сервер не подтвердил полную сверку/);
});

test('allocating a posted receipt requires a current token, allowed category and explanation',async t=>{
 const calls=[],row={id:44,date:'2026-10-30',amount:'100',currency:'UZS',account_name:'Bank',correspondent_name:'Synthetic',document_number:'1',category_id:8,edit_token:'current-snapshot'};
 const categories=[{id:8,name:'Unallocated',type:'income',activity:'unclassified'},{id:9,name:'Sales',type:'income'},{id:10,name:'Retired',type:'income',retired:true},{id:11,name:'Expense',type:'outcome'}];
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/outgoing-unallocated')return {items:[]};if(url==='/api/bank-statements/income-unallocated')return {items:[row]};if(url.endsWith('/income-category'))return {};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,categories,canAllocate:true});t.after(view.unmount);await settle();
 assert.deepEqual(view.state.incomeCategories.map(c=>c.id),[9]);
 view.state.allocationActions={44:{categoryId:'9',reason:'short'}};await view.state.assignIncome(row);assert.equal(calls.filter(([url])=>url.endsWith('/income-category')).length,0);
 view.state.allocationActions={44:{categoryId:'11',reason:'Valid explanation'}};await view.state.assignIncome(row);assert.equal(calls.filter(([url])=>url.endsWith('/income-category')).length,0);
 view.state.allocationActions={44:{categoryId:'9',reason:'Verified bank receipt'}};await view.state.assignIncome(row);
 const call=calls.find(([url])=>url.endsWith('/income-category'));assert.deepEqual(JSON.parse(call[1].body),{category_id:9,edit_token:'current-snapshot',reason:'Verified bank receipt'});
 assert.match(text(view.container),/Поступления без статьи/);
});

test('allocating a posted external debit requires an expense article, a current token and an explanation',async t=>{
 const calls=[],row={id:90,date:'2026-10-30',amount:'35',currency:'UZS',account_name:'Bank',correspondent_name:'Synthetic',document_number:'3',category_id:8,edit_token:'snapshot'};
 const categories=[{id:8,name:'Unallocated',type:'outcome',activity:'unclassified'},{id:9,name:'Expense',type:'outcome'},{id:10,name:'Retired',type:'outcome',retired:true},{id:11,name:'Income',type:'income'}];
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/income-unallocated')return {items:[]};if(url==='/api/bank-statements/outgoing-unallocated')return {items:[row]};if(url.endsWith('/outgoing-category'))return {};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,categories,canAllocate:true});t.after(view.unmount);await settle();
 assert.deepEqual(view.state.feeCategories.map(c=>c.id),[9]);assert.match(text(view.container),/изменится фактическое использование бюджета/);assert.match(text(view.container),/жёсткого лимита сначала пересмотрите бюджет/);
 view.state.outgoingActions={90:{categoryId:'11',reason:'Correct reason'}};await view.state.assignOutgoing(row);assert.equal(calls.filter(([url])=>url.endsWith('/outgoing-category')).length,0);
 view.state.outgoingActions={90:{categoryId:'9',reason:'short'}};await view.state.assignOutgoing(row);assert.equal(calls.filter(([url])=>url.endsWith('/outgoing-category')).length,0);
 view.state.outgoingActions={90:{categoryId:'9',reason:'Checked bank expense'}};await view.state.assignOutgoing(row);
 const call=calls.find(([url])=>url.endsWith('/outgoing-category'));assert.deepEqual(JSON.parse(call[1].body),{category_id:9,edit_token:'snapshot',reason:'Checked bank expense'});
});

test('a hard-budget rejection stays visible and does not report an expense as classified',async t=>{
 const row={id:90,date:'2026-10-30',amount:'35',currency:'UZS',account_name:'Bank',correspondent_name:'Synthetic',document_number:'3',category_id:8,edit_token:'snapshot'};
 const api=async(url)=>{if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/income-unallocated')return {items:[]};if(url==='/api/bank-statements/outgoing-unallocated')return {items:[row]};if(url.endsWith('/outgoing-category'))throw Object.assign(Error('Жёсткий лимит превышен. Сначала пересмотрите утверждённый бюджет.'),{status:409});throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,categories:[{id:9,name:'Expense',type:'outcome'}],canAllocate:true});t.after(view.unmount);await settle();view.state.outgoingActions={90:{categoryId:'9',reason:'Checked bank expense'}};await view.state.assignOutgoing(row);await settle();
 assert.match(text(view.container),/Жёсткий лимит превышен/);assert.equal(view.state.outgoingUnallocated.length,1);
});

test('outgoing candidates without signed server readiness remain pending during partial reconciliation',async t=>{
 const api=async(url)=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return {...statement,full_reconciliation:false,rows:[{id:3,date:'2026-10-30',direction:'out',amount:'5',status:'outgoing_candidate',category_source:'unclassified_out'}]};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await settle();
 assert.match(text(view.container),/Остаётся на проверке/);assert.match(text(view.container),/Не распределено/);assert.doesNotMatch(text(view.container),/Списание будет проведено/);
});

test('successful statement confirms how many unallocated external debits were posted',async t=>{
 const api=async(url)=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return {...statement,rows:[{id:3,date:'2026-10-30',direction:'out',amount:'5',status:'outgoing_candidate',category_source:'unclassified_out'}]};if(url.endsWith('/commit'))return {id:7,status:'committed',auto_paid:0,linked_paid:0,review:0,auto_outgoing:1,full_reconciliation:true};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());
 assert.match(text(view.container),/Списание будет проведено/);await (view.state.accountConfirmed=true,view.state.postStatement());await settle();
 assert.match(text(view.container),/Внешних списаний проведено: 1/);
});

test('reprocessing requires a current server preview and invalidates it when article changes',async t=>{
 const calls=[],batches=[{id:7,account_name:'Bank',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30',filename:'synthetic.xls'}];
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/income-unallocated')return {items:[]};if(url==='/api/bank-statements/reprocess/batches')return {items:batches};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.endsWith('/reprocess/preview'))return {batch_id:7,preview_token:'snapshot-old',full_reconciliation:true,opening_matches:true,statement_opening:'100.00',site_opening:'100.00',rows:[{id:3,date:'2026-10-30',direction:'in',status:'income_candidate',amount:'10.00'},{id:4,date:'2026-10-30',direction:'out',status:'auto_paid',amount:'20.00'}]};if(url.endsWith('/reprocess/commit'))return {posted:1,linked:0,review:0,full_reconciliation:true};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,categories:[{id:4,name:'Fee',type:'outcome'}],canPost:true});t.after(view.unmount);await settle();
 view.state.selectedOldBatch='7';await settle();await view.state.previewOldBatch();assert.match(text(view.container),/Поступление будет проведено/);assert.match(text(view.container),/Заявка оплачена/);assert.match(text(view.container),/Остаток на начало по выписке/);
 view.state.feeCategoryId='4';await settle();assert.equal(view.state.reprocessPreview,null);await view.state.commitOldBatch();assert.equal(calls.filter(([url])=>url.endsWith('/reprocess/commit')).length,0);
 await view.state.previewOldBatch();await view.state.commitOldBatch();
 assert.deepEqual(JSON.parse(calls.find(([url])=>url.endsWith('/reprocess/commit'))[1].body),{fee_category_id:4,preview_token:'snapshot-old',confirm:true});
 assert.match(text(view.container),/Повторная проверка завершена/);
});

test('reprocess access changes discard stale previews and load eligible statements when restored',async t=>{
 let resolveOld; let requests=0;
 const api=async url=>{
  if(url==='/api/bank-statements/settings')return {fee_category_id:null};
  if(url==='/api/bank-statements/reprocess/batches'){
   requests++; if(requests===1)return new Promise(resolve=>{resolveOld=resolve});
   return {items:[{id:8,filename:'current.xls',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30'}]};
  }
  return {items:[]};
 };
 const view=mount(component,{api,companyId:1,accounts,canPost:true});t.after(view.unmount);await settle();
 assert.equal(requests,1);view.app._instance.props.canPost=false;await settle();
 resolveOld({items:[{id:7,filename:'stale.xls'}]});await settle();assert.equal(view.state.oldBatches.length,0);
 view.app._instance.props.canPost=true;await settle();assert.equal(requests,2);
 assert.equal(view.state.oldBatches[0].id,8);assert.match(text(view.container),/Повторная проверка загруженной выписки/);
});

test('a stale preview must be reloaded before attempting another commit',async t=>{
 let attempts=0;const api=async(url)=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return {fee_category_id:null};if(url.includes('/preview?'))return statement;if(url.endsWith('/commit')){attempts++;throw Object.assign(Error('changed'),{status:409})}throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});t.after(view.unmount);await settle();view.state.accountId='21';view.state.currency='UZS';await settle();await view.state.upload(event());await (view.state.accountConfirmed=true,view.state.postStatement());await (view.state.accountConfirmed=true,view.state.postStatement());
 assert.equal(attempts,1);assert.equal(view.state.preview,null);assert.match(text(view.container),/Данные изменились/);
});

test('a delayed company setting cannot replace a category explicitly selected by the user',async t=>{
 let resolveSetting;const api=async url=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return new Promise(resolve=>{resolveSetting=resolve});throw Error('unexpected')};
 const categories=[{id:4,name:'Fee 1',type:'outcome'},{id:5,name:'Fee 2',type:'outcome'}];
 const view=mount(component,{api,companyId:1,accounts,categories,canImport:true});t.after(view.unmount);await settle();
 view.state.feeCategoryId='4';view.state.feeTouched=true;resolveSetting({fee_category_id:5});await settle();
 assert.equal(view.state.feeCategoryId,'4');
});

test('choosing a file immediately waits for its company fee setting and sends one preview', async t => {
  let settingsReady;
  const posts = [];
  const api = async (url, options = {}) => {
    if (url.endsWith('/settings')) return new Promise(resolve => {settingsReady = resolve});
    if (options.method === 'POST') {posts.push(url); return statement;}
    return {items:[]};
  };
  const categories = [{id:4, name:'Synthetic fee', type:'outcome'}];
  const view = mount(component, {api, companyId:1, accounts, categories, canImport:true, canPost:true});
  t.after(view.unmount);
  const pending = view.state.upload(event());
  await view.state.upload(event());
  assert.deepEqual(posts, []);
  settingsReady({fee_category_id:4});
  await pending;
  assert.deepEqual(posts, ['/api/bank-statements/preview?account_id=21&currency=UZS&fee_category_id=4']);
  assert.equal(view.state.preview.id, statement.id);
});

test('switching firms while upload waits for fee settings discards the earlier file', async t => {
  const settings = [], posts = [];
  const api = async (url, options = {}) => {
    if (url.endsWith('/settings')) return new Promise(resolve => {settings.push(resolve)});
    if (options.method === 'POST') {posts.push(url); return statement;}
    return {items:[]};
  };
  const view = mount(component, {api, companyId:1, accounts, canImport:true, canPost:true});
  t.after(view.unmount);
  const pending = view.state.upload(event());
  view.app._instance.props.companyId = 2;
  await settle();
  settings.forEach(resolve => resolve({fee_category_id:null}));
  await pending;
  assert.deepEqual(posts, []);
  assert.equal(view.state.preview, null);
});

test('an earlier company response cannot restore its fee article after a company switch',async t=>{
 const settings=[];const api=async url=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url==='/api/bank-statements/settings')return new Promise(resolve=>{settings.push(resolve)});throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,categories:[{id:4,name:'Fee A',type:'outcome'},{id:5,name:'Fee B',type:'outcome'}],canImport:true});t.after(view.unmount);await settle();
 view.app._instance.props.companyId=2;await settle();assert.equal(settings.length,2);settings[1]({fee_category_id:5});await settle();settings[0]({fee_category_id:4});await settle();
 assert.equal(view.state.feeCategoryId,'5');
});

test('review-only permissions allow assigning an unallocated receipt but not reprocessing',async t=>{
 const calls=[],row={id:71,date:'2026-10-30',amount:'15',currency:'UZS',account_name:'Bank',correspondent_name:'Synthetic',document_number:'doc',category_id:8,edit_token:'token'};
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews'||url==='/api/bank-statements/outgoing-unallocated')return {items:[]};if(url==='/api/bank-statements/income-unallocated')return {items:[row]};if(url.endsWith('/income-category'))return {};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,categories:[{id:9,name:'Income',type:'income'}],canReview:true,canAllocate:true,canPost:false,canImport:false});t.after(view.unmount);await settle();
 assert.match(text(view.container),/Поступления без статьи/);assert.doesNotMatch(text(view.container),/Повторная проверка загруженной выписки/);
 view.state.allocationActions={71:{categoryId:'9',reason:'Bank entry checked'}};await view.state.assignIncome(row);
 assert.equal(calls.filter(([url])=>url.endsWith('/income-category')).length,1);assert.equal(calls.filter(([url])=>url.includes('/reprocess/')).length,0);
});

test('read-only ledger user cannot submit an income allocation even when method is called directly',async t=>{
 let writes=0;const api=async(url,options={})=>{if(options.method==='POST')writes++;return {items:[]}};
 const view=mount(component,{api,companyId:1,accounts,categories:[{id:9,name:'Income',type:'income'}],canReview:false,canAllocate:false,canPost:false});t.after(view.unmount);await settle();
 view.state.allocationActions={71:{categoryId:'9',reason:'Bank entry checked'}};await view.state.assignIncome({id:71,category_id:8,edit_token:'token'});
 assert.equal(writes,0);assert.doesNotMatch(text(view.container),/Поступления без статьи/);
});

test('duplicate resolution requires a previously posted candidate, token, reason and explicit confirmation',async t=>{
 const calls=[],row={id:88,status:'ambiguous_duplicate',date:'2026-10-30',direction:'in',amount:'10.00',currency:'UZS'};
 const previous={line_id:45,batch_id:3,date:'2026-10-30',document_number:'D1',account_name:'Synthetic bank',amount:'10.00',currency:'UZS',ledger_id:21,token:'candidate-token'};
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews')return {items:[row]};if(url.endsWith('/duplicate-candidates'))return {items:[previous]};if(url.endsWith('/duplicate-resolve'))return {ok:true};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();await view.state.findDuplicateCandidates(row);
 view.state.duplicateActions[88].selected='45';view.state.duplicateActions[88].note='short';view.state.duplicateActions[88].confirm=true;await view.state.resolveDuplicate(row);assert.equal(calls.filter(([url])=>url.endsWith('/duplicate-resolve')).length,0);
 view.state.duplicateActions[88].note='Checked bank duplicate';view.state.duplicateActions[88].confirm=false;await view.state.resolveDuplicate(row);assert.equal(calls.filter(([url])=>url.endsWith('/duplicate-resolve')).length,0);
 view.state.duplicateActions[88].confirm=true;view.state.duplicateActions[88].items[0].token='';await view.state.resolveDuplicate(row);assert.equal(calls.filter(([url])=>url.endsWith('/duplicate-resolve')).length,0);view.state.duplicateActions[88].items[0].token='candidate-token';
 view.state.duplicateActions[88].confirm=true;await view.state.resolveDuplicate(row);const call=calls.find(([url])=>url.endsWith('/duplicate-resolve'));
 assert.deepEqual(JSON.parse(call[1].body),{prior_line_id:45,token:'candidate-token',reason:'Checked bank duplicate',confirm:true});
});

test('duplicate resolution instructions are available in Uzbek',async t=>{
 const previous=lang.value;setLang('uz');t.after(()=>setLang(previous));
 const row={id:88,status:'ambiguous_duplicate',date:'2026-10-30',direction:'out',amount:'10.00',currency:'UZS'};
 const api=async url=>url==='/api/bank-statements/reviews'?{items:[row]}:{items:[]};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();
 assert.match(text(view.container),/Avval o‘tkazilgan operatsiyani topish/);await view.state.findDuplicateCandidates(row);await settle();
 assert.match(text(view.container),/takror tekshiruvda qoladi/i);
});

test('duplicate tools are never shown or executed without review permission',async t=>{
 const calls=[],row={id:88,status:'ambiguous_duplicate',date:'2026-10-30',direction:'out',amount:'10.00',currency:'UZS'};
 const api=async(url,options={})=>{calls.push([url,options]);return {items:[row]}};
 const view=mount(component,{api,companyId:1,accounts,canReview:false});t.after(view.unmount);await settle();
 assert.doesNotMatch(text(view.container),/Найти ранее проведённую операцию/);await view.state.findDuplicateCandidates(row);await view.state.resolveDuplicate(row);
 assert.deepEqual(calls.map(([url])=>url),['/api/bank-statements/reviews']);
});

test('admin existing-fact correction links duplicates and transfers without enabling payment or classification',async t=>{
 const calls=[],duplicate={id:88,status:'ambiguous_duplicate',date:'2026-10-30',direction:'out',amount:'10.00',currency:'UZS'},transfer={id:91,status:'review',date:'2026-10-30',direction:'out',amount:'10.00',currency:'UZS'};
 const prior={line_id:45,ledger_id:21,token:'duplicate-token'},existing={ledger_id:51,token:'transfer-token',from_account:'Bank A',to_account:'Bank B',currency:'UZS',amount:'10.00'};
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews')return {items:[duplicate,transfer]};if(url.endsWith('/duplicate-candidates'))return {items:[prior]};if(url.endsWith('/transfer-candidates'))return {items:[existing]};if(url.endsWith('/duplicate-resolve')||url.endsWith('/transfer-link'))return {ok:true};throw Error('unexpected endpoint '+url)};
 const view=mount(component,{api,companyId:1,accounts,canLinkExistingBankFacts:true});t.after(view.unmount);await settle();
 assert.match(text(view.container),/Новая оплата не создаётся/);assert.match(text(view.container),/Найти ранее проведённую операцию/);assert.match(text(view.container),/Найти оформленный перевод/);assert.doesNotMatch(text(view.container),/Найти заявку для сопоставления|Подтвердить сопоставление/);
 await view.state.findDuplicateCandidates(duplicate);Object.assign(view.state.duplicateActions[88],{selected:'45',note:'Existing duplicate checked',confirm:true});await view.state.resolveDuplicate(duplicate);
 await view.state.findTransferCandidates(transfer);Object.assign(view.state.transferActions[91],{selected:'51',note:'Existing transfer checked',confirm:true});await view.state.linkTransfer(transfer);
 view.state.matchActions[91]={items:[{id:17,version:3}],selected:'17',note:'Must not pay request',confirm:true};view.state.reviewActions[91]={classification:'bank_fee',note:'Must not classify'};
 await view.state.findCandidates(transfer);await view.state.matchRequest(transfer);await view.state.saveReview(transfer);
 const posts=calls.filter(([,options])=>options.method==='POST');assert.deepEqual(posts.map(([url])=>url),['/api/bank-statements/lines/88/duplicate-resolve','/api/bank-statements/lines/91/transfer-link']);
 assert.deepEqual(JSON.parse(posts[0][1].body),{prior_line_id:45,token:'duplicate-token',reason:'Existing duplicate checked',confirm:true});assert.deepEqual(JSON.parse(posts[1][1].body),{ledger_id:51,token:'transfer-token',reason:'Existing transfer checked',confirm:true});
});

test('revoking existing-fact correction clears signed choices and discards an in-flight candidate response',async t=>{
 let finish;const calls=[],duplicate={id:88,status:'ambiguous_duplicate'},transfer={id:91,status:'review'};
 const api=async(url,options={})=>{calls.push([url,options]);if(url.endsWith('/duplicate-candidates'))return new Promise(resolve=>{finish=resolve});return {items:[]}};
 const view=mount(component,{api,companyId:1,accounts,canLinkExistingBankFacts:true});t.after(view.unmount);await settle();
 view.state.transferActions[91]={items:[{ledger_id:51,token:'old-token'}],selected:'51',note:'Previously checked transfer',confirm:true};
 const pending=view.state.findDuplicateCandidates(duplicate);await settle();view.app._instance.props.canLinkExistingBankFacts=false;await settle();
 assert.deepEqual(Object.keys(view.state.transferActions),[]);assert.deepEqual(Object.keys(view.state.duplicateActions),[]);
 finish({items:[{line_id:45,ledger_id:21,token:'late-token'}]});await pending;await settle();assert.equal(view.state.duplicateActions[88],undefined);assert.equal(view.state.reviewBusy,null);
 await view.state.resolveDuplicate(duplicate);await view.state.findTransferCandidates(transfer);await view.state.linkTransfer(transfer);assert.equal(calls.some(([,options])=>options.method==='POST'),false);assert.doesNotMatch(text(view.container),/Найти ранее проведённую операцию|Найти оформленный перевод/);
});

test('admin existing-fact correction explanation is translated into Uzbek',async t=>{
 const previous=lang.value;setLang('uz');t.after(()=>setLang(previous));
 const view=mount(component,{api:async()=>({items:[]}),companyId:1,accounts,canLinkExistingBankFacts:true});t.after(view.unmount);await settle();
 assert.match(text(view.container),/Administrator takror yoki o‘tkazmani avval qayd etilgan operatsiya bilan bog‘lashi mumkin/);assert.match(text(view.container),/Yangi to‘lov yaratilmaydi/);assert.doesNotMatch(text(view.container),/Новая оплата/);
});

test('a late duplicate-candidate response cannot leak across a company change',async t=>{
 let finish;const row={id:88,status:'ambiguous_duplicate'};
 const api=async(url)=>{if(url==='/api/bank-statements/reviews')return {items:[]};if(url.endsWith('/duplicate-candidates'))return new Promise(resolve=>{finish=resolve});throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();const pending=view.state.findDuplicateCandidates(row);await settle();
 view.app._instance.props.companyId=2;await settle();finish({items:[{line_id:45,ledger_id:21,token:'token'}]});await pending;await settle();
 assert.equal(view.state.duplicateActions[88],undefined);assert.equal(view.state.reviewBusy,null);
});

test('transfer link shows both accounts and requires the selected token, explanation and confirmation',async t=>{
 const calls=[],row={id:91,status:'review',date:'2026-10-30',direction:'out',amount:'10',currency:'UZS'};
 const candidate={ledger_id:51,date:'2026-10-30',amount:'10',currency:'UZS',from_account:'Bank A',to_account:'Bank B',reference:'D123',counterparty_account_confirmed:false,token:'transfer-token'};
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/reviews')return {items:[row]};if(url.endsWith('/transfer-candidates'))return {items:[candidate]};if(url.endsWith('/transfer-link'))return {ok:true};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();await view.state.findTransferCandidates(row);await settle();
 assert.match(text(view.container),/Bank A.*Bank B.*D123/);let action=view.state.transferActions[91];action.selected='51';await settle();assert.match(text(view.container),/Счёт другой стороны не подтверждён/);
 action.note='short';action.confirm=true;await view.state.linkTransfer(row);action.note='Checked bank transfer';action.confirm=false;await view.state.linkTransfer(row);action.confirm=true;action.items[0].token='';await view.state.linkTransfer(row);assert.equal(calls.filter(([url])=>url.endsWith('/transfer-link')).length,0);
 action.items[0].token='transfer-token';await view.state.linkTransfer(row);const call=calls.find(([url])=>url.endsWith('/transfer-link'));assert.deepEqual(JSON.parse(call[1].body),{ledger_id:51,token:'transfer-token',reason:'Checked bank transfer',confirm:true});
});

test('transfer candidate selection resets confirmation and displays confirmed counterparty correctly',async t=>{
 const row={id:92,status:'reviewed',date:'2026-10-30',direction:'in',amount:'10',currency:'UZS'};
 const candidate={ledger_id:52,date:'2026-10-30',amount:'10',currency:'UZS',from_account:'Bank A',to_account:'Bank B',reference:'D124',counterparty_account_confirmed:true,token:'token'};
 const api=async url=>url.endsWith('/transfer-candidates')?{items:[candidate]}:{items:[row]};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();await view.state.findTransferCandidates(row);view.state.transferActions[92].selected='52';await settle();
 assert.match(text(view.container),/Счёт другой стороны подтверждён выпиской/);assert.doesNotMatch(text(view.container),/Счёт другой стороны не подтверждён/);
 view.state.transferActions[92].note='Previously confirmed';view.state.transferActions[92].confirm=true;view.state.resetSelectionConfirmation(view.state.transferActions,row);assert.equal(view.state.transferActions[92].note,'');assert.equal(view.state.transferActions[92].confirm,false);
});

test('transfer tools require review rights and eligible status',async t=>{
 const calls=[],row={id:93,status:'review',date:'2026-10-30',direction:'out',amount:'10',currency:'UZS'};const api=async url=>{calls.push(url);return {items:[row]}};
 const view=mount(component,{api,companyId:1,accounts,canReview:false});t.after(view.unmount);await settle();assert.doesNotMatch(text(view.container),/Найти оформленный перевод/);await view.state.findTransferCandidates(row);await view.state.linkTransfer(row);assert.deepEqual(calls,['/api/bank-statements/reviews']);
});

test('empty transfer candidates remain under review, and stale responses cannot cross companies',async t=>{
 let finish;const row={id:94,status:'review',date:'2026-10-30',direction:'out',amount:'10',currency:'UZS'};let delayed=false;
 const api=async url=>{if(url==='/api/bank-statements/reviews')return {items:[row]};if(url.endsWith('/transfer-candidates'))return delayed?new Promise(resolve=>{finish=resolve}):{items:[]};throw Error('unexpected')};
 const view=mount(component,{api,companyId:1,accounts,canReview:true});t.after(view.unmount);await settle();await view.state.findTransferCandidates(row);await settle();assert.match(text(view.container),/Подходящий оформленный перевод не найден/);
 delayed=true;const pending=view.state.findTransferCandidates(row);await settle();view.app._instance.props.companyId=2;await settle();finish({items:[{ledger_id:52,token:'token'}]});await pending;await settle();assert.equal(view.state.transferActions[94],undefined);assert.equal(view.state.reviewBusy,null);
});

test('unreconciled bank accounts warn authorized staff, and zero or cash accounts do not',async t=>{
 const scoped=[{id:21,name:'Blocked bank',kind:'bank',currency:'UZS',unreconciled_statements:2},{id:22,name:'Cash',kind:'cash',currency:'UZS',unreconciled_statements:1},{id:23,name:'Clear bank',kind:'bank',currency:'UZS',unreconciled_statements:0}];
 const api=async()=>({items:[]});const view=mount(component,{api,companyId:1,accounts:scoped,canReview:true});t.after(view.unmount);await settle();
 const warning=find(view.container,node=>node.props?.role==='status'&&text(node).includes('Выписок с такими строками'));
 assert.ok(warning);assert.match(text(warning),/Банк уже списал эти суммы/);
 assert.deepEqual(all(warning,node=>node.tag==='li').map(node=>text(node).trim()),['Blocked bank · UZS — Выписок с такими строками: 2']);
 const readOnly=mount(component,{api,companyId:1,accounts:scoped});t.after(readOnly.unmount);await settle();assert.doesNotMatch(text(readOnly.container),/Выписок с такими строками/);
});

test('overview warns on unreconciled accounts in selected currency and links to operations',async t=>{
 const api=async url=>url.startsWith('/api/accounts')||url.startsWith('/api/budgets')?[]:url.startsWith('/api/requests')||url.startsWith('/api/ledger')?{items:[],total:0}:{};let destination;
 const view=mount(overview,{api,companyId:1,currency:'UZS',today:'2026-10-30',has:p=>['view','ledger'].includes(p),canDecide:()=>false,onGo:value=>{destination=value}});t.after(view.unmount);await settle();
 view.state.s.activeAccounts=[{id:1,currency:'USD',unreconciled_statements:2},{id:2,currency:'UZS',unreconciled_statements:0}];await settle();assert.doesNotMatch(text(view.container),/Остаток сайта не сверен/);
 view.state.s.activeAccounts[1].unreconciled_statements=1;await settle();assert.match(text(view.container),/Остаток сайта не сверен с банком/);assert.match(text(view.container),/в выписках этого счёта есть строки на проверке/);
 const button=find(view.container,node=>node.tag==='button'&&text(node).includes('Перейти к операциям'));assert.ok(button);button.props.onClick();assert.equal(destination,'ledger');
 view.state.s.activeAccounts[1].unreconciled_statements=0;await settle();assert.doesNotMatch(text(view.container),/Остаток сайта не сверен/);
});

test('only holding admin can review and delete a statement with an explicit reason and confirmation',async t=>{
 const calls=[];let changed=0;
 const batch={id:73,filename:'synthetic.xls',account_name:'Synthetic bank',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30',operation_count:2,linked_count:1,delete_token:'snapshot-token'};
 let items=[batch];
 const api=async(url,options={})=>{calls.push([url,options]);if(url==='/api/bank-statements/admin/batches')return {items};if(url==='/api/bank-statements/73/delete-preview')return batch;if(url==='/api/bank-statements/73/delete'){items=[];return {ok:true}};return {items:[]}};
 const viewer=mount(component,{api,companyId:1,accounts,canDeleteStatements:false});t.after(viewer.unmount);await settle();
 assert.doesNotMatch(text(viewer.container),/Удаление выписки администратором/);await viewer.state.selectDeleteBatch(batch);await viewer.state.deleteStatement();assert.equal(calls.some(([url])=>url.includes('/admin/batches')||url.endsWith('/delete')),false);
 const view=mount(component,{api,companyId:1,accounts,canDeleteStatements:true,onChanged:()=>changed++});t.after(view.unmount);await settle();
 assert.match(text(view.container),/synthetic.xls/);assert.match(text(view.container),/Создано выпиской: 2/);assert.match(text(view.container),/Ранее существовало: 1/);
 await view.state.selectDeleteBatch(batch);view.state.deleteConfirmed=true;view.state.deleteReason='коротко';await view.state.deleteStatement();assert.equal(calls.filter(([url])=>url.endsWith('/delete')).length,0);
 view.state.deleteReason='Тестовое обоснование';view.state.deleteConfirmed=false;await view.state.deleteStatement();assert.equal(calls.filter(([url])=>url.endsWith('/delete')).length,0);
 view.state.deleteConfirmed=true;await view.state.deleteStatement();await settle();
 assert.deepEqual(JSON.parse(calls.find(([url])=>url.endsWith('/delete'))[1].body),{confirm:true,reason:'Тестовое обоснование',expected:'snapshot-token'});
 assert.equal(changed,1);assert.match(text(view.container),/Выписка удалена, её операции отменены/);assert.doesNotMatch(text(view.container),/synthetic.xls/);
});

test('statement deletion after an uncertain response is not repeated before a fresh read',async t=>{
 let attempts=0;const batch={id:73,filename:'synthetic.xls',account_name:'Synthetic',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30',operation_count:1,linked_count:0,delete_token:'version'};
 const api=async(url)=>{if(url==='/api/bank-statements/admin/batches')return {items:[batch]};if(url.endsWith('/delete-preview'))return batch;if(url.endsWith('/delete')){attempts++;throw Error('network')};return {items:[]}};
 const view=mount(component,{api,companyId:1,accounts,canDeleteStatements:true});t.after(view.unmount);await settle();
 await view.state.selectDeleteBatch(batch);view.state.deleteReason='Тестовая причина удаления';view.state.deleteConfirmed=true;
 await view.state.deleteStatement();await view.state.deleteStatement();assert.equal(attempts,1);assert.match(text(view.container),/Ответ об удалении не получен/);
 await view.state.loadAdminBatches();assert.equal(view.state.deleteUncertain,false);assert.equal(view.state.deleteBatchId,null);
});

test('admin statement list and deletion completion are scoped to the current company',async t=>{
 let resolveFirst,resolveDelete;const calls=[];const batch={id:73,filename:'one.xls',account_name:'Synthetic',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30',operation_count:1,linked_count:0,delete_token:'v'};
 let read=0,changed=0;const api=async(url)=>{calls.push(url);if(url==='/api/bank-statements/admin/batches'){read++;if(read===1)return new Promise(resolve=>resolveFirst=resolve);return {items:[{...batch,id:74,filename:'two.xls'}]}}if(url.endsWith('/delete-preview'))return {...batch,id:74,filename:'two.xls'};if(url.endsWith('/delete'))return new Promise(resolve=>resolveDelete=resolve);return {items:[]}};
 const view=mount(component,{api,companyId:1,accounts,canDeleteStatements:true,onChanged:()=>changed++});t.after(view.unmount);await settle();
 view.app._instance.props.companyId=2;await settle();resolveFirst({items:[batch]});await settle();assert.match(text(view.container),/two.xls/);assert.doesNotMatch(text(view.container),/one.xls/);
 await view.state.selectDeleteBatch({...batch,id:74,filename:'two.xls'});view.state.deleteReason='Подробная причина';view.state.deleteConfirmed=true;const pending=view.state.deleteStatement();await settle();view.app._instance.props.companyId=3;await settle();resolveDelete({ok:true});await pending;await settle();assert.equal(changed,0);assert.doesNotMatch(text(view.container),/Выписка удалена/);
});

test('statement deletion actions are translated to Uzbek',async t=>{
 const previous=lang.value;setLang('uz');t.after(()=>setLang(previous));
 const api=async url=>url==='/api/bank-statements/admin/batches'?{items:[]}:{items:[]};const view=mount(component,{api,companyId:1,accounts,canDeleteStatements:true});t.after(view.unmount);await settle();assert.match(text(view.container),/Administrator tomonidan bank ko‘chirmasini o‘chirish/);assert.match(text(view.container),/Yuklangan ko‘chirmalar yo‘q/);
});

test('revoking admin access discards statement deletion controls and prevents submission',async t=>{
 const calls=[];const batch={id:73,filename:'synthetic.xls',account_name:'Synthetic',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30',operation_count:1,linked_count:0,delete_token:'version'};
 const api=async(url)=>{calls.push(url);return url==='/api/bank-statements/admin/batches'?{items:[batch]}:url.endsWith('/delete-preview')?batch:{items:[]}};
 const view=mount(component,{api,companyId:1,accounts,canDeleteStatements:true});t.after(view.unmount);await settle();await view.state.selectDeleteBatch(batch);view.state.deleteReason='Подробная причина';view.state.deleteConfirmed=true;
 view.app._instance.props.canDeleteStatements=false;await settle();assert.doesNotMatch(text(view.container),/Удаление выписки администратором/);await view.state.deleteStatement();assert.equal(calls.some(url=>url.endsWith('/delete')),false);
});

test('a server error during deletion requires a refreshed list before retry',async t=>{
 let attempts=0;const batch={id:73,filename:'synthetic.xls',status:'committed',account_name:'Synthetic',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30',operation_count:1,linked_count:0,delete_token:'version'};
 const api=async url=>{if(url==='/api/bank-statements/admin/batches')return {items:[batch]};if(url.endsWith('/delete-preview'))return batch;if(url.endsWith('/delete')){attempts++;throw Object.assign(Error('server'),{status:500})}return {items:[]}};
 const view=mount(component,{api,companyId:1,accounts,canDeleteStatements:true});t.after(view.unmount);await settle();await view.state.selectDeleteBatch(batch);view.state.deleteReason='Подробная причина';view.state.deleteConfirmed=true;
 await view.state.deleteStatement();await view.state.deleteStatement();assert.equal(attempts,1);assert.equal(view.state.deleteUncertain,true);
});

test('late deletion preview cannot be applied to another company',async t=>{
 let finish;const batch={id:73,filename:'one.xls',status:'committed',account_name:'Synthetic',currency:'UZS',period_from:'2026-10-30',period_to:'2026-10-30',operation_count:1,linked_count:0};
 const api=async url=>url==='/api/bank-statements/admin/batches'?{items:[batch]}:url.endsWith('/delete-preview')?new Promise(resolve=>finish=resolve):{items:[]};
 const view=mount(component,{api,companyId:1,accounts,canDeleteStatements:true});t.after(view.unmount);await settle();const pending=view.state.selectDeleteBatch(batch);await settle();view.app._instance.props.companyId=2;await settle();finish({...batch,delete_token:'old-company'});await pending;await settle();assert.equal(view.state.deletePreview,null);assert.equal(view.state.deleteBatchId,null);assert.doesNotMatch(text(view.container),/Подтвердите удаление выписки/);
});
test('blocked account shortcut opens only the marked statement for preview',async t=>{
 const calls=[];
 const batch={account_id:21,period_from:'2026-01-01',period_to:'2026-01-02'};
 const api=async url=>{
  calls.push(url);
  if(url.endsWith('/reprocess/batches'))return {items:[{...batch,id:51,requires_reconciliation:true},{...batch,id:52,requires_reconciliation:false}]};
  if(url.endsWith('/51/reprocess/preview'))return {batch_id:51,full_reconciliation:false};
  return {items:[]};
 };
 const view=mount(component,{api,companyId:1,accounts:[{...accounts[0],unreconciled_statements:1}],canPost:true});t.after(view.unmount);await settle();
 const buttons=all(view.container,n=>n.tag==='button'&&text(n).includes('Открыть выписку ·'));
 assert.equal(buttons.length,1);
 await buttons[0].props.onClick();await settle();
 assert.equal(view.state.selectedOldBatch,'51');
 assert.ok(calls.includes('/api/bank-statements/51/reprocess/preview'));
 assert.ok(calls.every(url=>!url.endsWith('/commit')));
});



test('a confirmed bank part shows remaining debt and does not count the request as closed', async t => {
  const commits = [];
  const part = {number:'CF-00009',original:'10000000.00',paid:'6000000.00',remaining:'4000000.00'};
  const api = async (url, opts={}) => {
    if (url.includes('/preview?')) return {...statement,rows:[{...statement.rows[0],posting_state:'ready',installment:part}]};
    if (url.endsWith('/commit')) {
      commits.push(JSON.parse(opts.body));
      return {...statement,status:'committed',auto_paid:0,partial_payments:[part],review:0,suspense:{count:1}};
    }
    return url.endsWith('/settings') ? {fee_category_id:null} : {items:[]};
  };
  const view = mount(component, {api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount);
  await settle();
  await view.state.upload(event(), true);
  await settle();
  const summary = text(view.container).replace(/\s/g,'');
  assert.equal(commits.length,1);
  assert.match(summary,/Закрытозаявок0/);
  assert.match(summary,/Частичнооплачено1/);
  assert.match(summary,/Наразбор1/);
  assert.match(summary,/CF-00009.*Осталосьоплатить4000000UZS/);
});

test('Drive discovers without posting and imports only the signed company file after a click',async t=>{
  const writes=[];
  const offer={account_id:21,account_name:accounts[0].name,start:'2026-10-29',end:'2026-10-30',
    digest:'f'.repeat(64),token:'1'.repeat(64),currency:'UZS',closing:'90.00'};
  const api=async(url,opts={})=>{
    if (opts.method==='POST') writes.push([url,JSON.parse(opts.body)]);
    if (url.endsWith('/settings')) return {fee_category_id:null,drive_enabled:true};
    if (url.endsWith('/drive/next')) return {statement:offer};
    if (url.endsWith('/drive/preview')) return statement;
    if (url.endsWith('/commit')) return {...statement,status:'committed',auto_paid:1,review:0,linked_paid:0};
    return {items:[]};
  };
  const view=mount(component,{api,companyId:1,accounts,canImport:true,canPost:true});
  t.after(view.unmount);
  await settle();
  assert.match(text(view.container),/Загрузить из BANK/);
  assert.equal(writes.length,0);
  await Promise.all([view.state.loadFromDrive(),view.state.loadFromDrive()]);
  await settle();
  assert.equal(writes.length,2);
  assert.deepEqual(writes[0],['/api/bank-statements/drive/preview',{account_id:21,digest:offer.digest,token:offer.token}]);
  assert.equal(writes[1][1].preview_token,statement.preview_token);
  assert.doesNotMatch(text(view.container),/Загрузить из BANK/);
});

test('upload auto-posts a reconciled statement once and leaves an inconsistent one in preview', async t => {
  for (const clean of [true, false]) {
    const commits = [];
    const api = async (url, opts={}) => {
      if (url.includes('/preview?')) return {...statement, full_reconciliation: clean};
      if (url.endsWith('/commit')) {
        commits.push(JSON.parse(opts.body));
        return {...statement, status:'committed', auto_paid:1, linked_paid:0, review:0};
      }
      return url.endsWith('/settings') ? {fee_category_id:null} : {items:[]};
    };
    const view = mount(component, {api, companyId:1, accounts, canImport:true, canPost:true});
    t.after(view.unmount);
    await settle();
    await view.state.upload(event(), true);
    assert.equal(commits.length, clean ? 1 : 0);
    if (clean) assert.equal(commits[0].preview_token, statement.preview_token);
  }
});
