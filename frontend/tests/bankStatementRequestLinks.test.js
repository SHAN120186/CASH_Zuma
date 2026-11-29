import {test} from 'node:test';
import assert from 'node:assert/strict';
import {compileComponent,mount,settle,text} from './helpers/mountVue.js';

const component=await compileComponent(new URL('../src/BankStatementRequestLinks.vue',import.meta.url));
const batches={items:[{id:7,filename:'synthetic.xls',account_id:3,account_name:'Synthetic bank',currency:'UZS',period_from:'2026-09-16',period_to:'2026-09-16'}],can_link:true,can_unlink:false};
const row={line_id:11,ledger_id:21,request_id:5,number:'CF-00005',request_version:4,date:'2026-09-16',document_number:'OTH001',
 counterparty:'Synthetic supplier',counterparty_inn:'300000005',request_counterparty:'Supplier',amount:'75.00',approved_on:'2026-09-16',
 from_category_name:'Не распределено — списания из банка',category_name:'Synthetic article',status:'ready',reason:''};
const blocked={...row,line_id:12,request_id:6,number:'CF-00006',status:'blocked',reason:'Банк списал деньги раньше утверждения заявки.'};
const snapshot={batch_id:7,currency:'UZS',token:'a'.repeat(64),rows:[row,blocked],ready_count:1,blocked_count:1,linked:[],can_link:true,can_unlink:false};
const reason='Банк уже списал оплату по этой заявке';

async function opened(api,props={}){
 const view=mount(component,{api,companyId:1,canView:true,...props});
 await view.state.loadBatches();view.state.selected='7';await settle();await view.state.check();
 return view;
}

test('hidden block never reads or writes',async t=>{
 const calls=[];const view=mount(component,{api:async url=>{calls.push(url);return batches;},companyId:1,canView:false});t.after(view.unmount);
 await view.state.loadBatches();view.state.selected='7';await view.state.check();await view.state.link();
 assert.deepEqual(calls,[]);assert.equal(text(view.container),'');
});

test('link needs a chosen row, a reason and confirmation; a double click sends one commit',async t=>{
 const calls=[];let finish,changed=0;
 const api=async(url,options)=>{calls.push([url,options]);if(url.endsWith('/batches'))return batches;if(url.endsWith('/preview'))return snapshot;return new Promise(resolve=>{finish=resolve;});};
 const view=await opened(api,{onChanged:()=>changed++});t.after(view.unmount);
 assert.match(text(view.container),/Можно привязать/);assert.match(text(view.container),/Банк списал деньги раньше утверждения заявки/);
 view.state.toggle(blocked,true);assert.deepEqual(view.state.chosen,[]);
 await view.state.link();assert.equal(calls.filter(([url])=>url.endsWith('/commit')).length,0);
 view.state.toggle(row,true);view.state.reason=reason;await view.state.link();
 assert.equal(calls.filter(([url])=>url.endsWith('/commit')).length,0,'confirmation is required');
 view.state.confirmed=true;const pending=view.state.link();await settle();await view.state.link();
 const commits=calls.filter(([url])=>url.endsWith('/commit'));
 assert.equal(commits.length,1);assert.equal(commits[0][0],'/api/bank-statements/7/request-links/commit');
 assert.deepEqual(JSON.parse(commits[0][1].body),{token:snapshot.token,line_ids:[11],reason,confirm:true});
 finish({batch_id:7,linked:1,items:[{line_id:11,request_id:5,number:'CF-00005'}],failed:[{line_id:13,request_id:8,number:'CF-00008',reason:'Synthetic hard budget'}]});await pending;await settle();
 assert.equal(changed,1);assert.match(text(view.container),/Привязано заявок: 1/);assert.match(text(view.container),/Не привязана CF-00008: Synthetic hard budget/);
 assert.equal(calls.filter(([url])=>url.endsWith('/preview')).length,2,'the result is read again');
});

test('a lost reply blocks a second commit until a fresh check',async t=>{
 let reads=0,commits=0;
 const api=async url=>{if(url.endsWith('/batches'))return batches;if(url.endsWith('/preview')){reads++;return snapshot;}commits++;throw Error('network');};
 const view=await opened(api);t.after(view.unmount);
 view.state.toggle(row,true);view.state.reason=reason;view.state.confirmed=true;await view.state.link();await view.state.link();
 assert.equal(commits,1);assert.equal(view.state.uncertain,true);assert.match(text(view.container),/Проверьте выписку заново перед повтором/);
 await view.state.check();assert.equal(view.state.uncertain,false);assert.equal(reads,2);assert.deepEqual(view.state.chosen,[]);
});

test('unlink needs a reason and sends the request version',async t=>{
 const calls=[];
 const linked={line_id:11,ledger_id:21,request_id:5,number:'CF-00005',request_version:5,date:'2026-09-16',document_number:'OTH001',
  counterparty:'Synthetic supplier',counterparty_inn:'300000005',request_counterparty:'Supplier',amount:'75.00',before_category_name:'Не распределено',can_unlink:true};
 const api=async(url,options)=>{calls.push([url,options]);if(url.endsWith('/batches'))return {...batches,can_link:false,can_unlink:true};
  if(url.endsWith('/preview'))return {...snapshot,rows:[],ready_count:0,linked:[linked],can_link:false,can_unlink:true};
  return {line_id:11,request_id:5,status:'approved',ledger_id:21,funds:{actual:'10.00',reserved:'75.00',available:'-65.00'}};};
 const view=await opened(api);t.after(view.unmount);
 assert.match(text(view.container),/Отвязать от заявки/);
 view.state.startUnlink(linked);view.state.unlinkReason='коротко';view.state.unlinkConfirmed=true;await view.state.unlink();
 assert.equal(calls.filter(([url])=>url.includes('/unlink')).length,0);
 view.state.unlinkReason='Списание оплатило другой счёт поставщика';await view.state.unlink();await settle();
 const sent=calls.find(([url])=>url.includes('/unlink'));
 assert.equal(sent[0],'/api/bank-statements/lines/11/request-link/unlink');
 assert.deepEqual(JSON.parse(sent[1].body),{request_id:5,request_version:5,reason:'Списание оплатило другой счёт поставщика',confirm:true});
 assert.match(text(view.container),/Заявка CF-00005 снова утверждена/);assert.match(text(view.container),/Доступно на счёте/);
});

test('company change discards a delayed preview',async t=>{
 let finish;
 const api=url=>url.endsWith('/batches')?Promise.resolve(batches):new Promise(resolve=>{finish=resolve;});
 const view=mount(component,{api,companyId:1,canView:true});t.after(view.unmount);
 await view.state.loadBatches();view.state.selected='7';await settle();
 const pending=view.state.check();await settle();view.app._instance.props.companyId=2;await settle();
 finish(snapshot);await pending;await settle();
 assert.equal(view.state.preview,null);assert.equal(view.state.busy,false);assert.deepEqual(view.state.batches,[]);
});
