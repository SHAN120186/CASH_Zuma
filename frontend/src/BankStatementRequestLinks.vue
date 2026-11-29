<script setup>
// The bank already paid an approved request, and a confirmed statement already
// posted that debit without the request. Linking closes the request with the
// same operation: no second expense, balances stay as they are.
import {ref, computed, watch, onUnmounted} from 'vue';
import {tx, N_} from './i18n/index.js';
import {toCents, formatCents, formatShortDate} from './overview/format.js';

const props=defineProps({api:{type:Function,required:true},companyId:{type:Number,required:true},canView:{type:Boolean,default:false}});
const emit=defineEmits(['changed']);
const batches=ref([]), batchesLoaded=ref(false), selected=ref(''), preview=ref(null), chosen=ref([]), reason=ref(''), confirmed=ref(false);
const busy=ref(false), uncertain=ref(false), error=ref(''), notice=ref(''), failed=ref([]), canLink=ref(false), canUnlink=ref(false);
const unlinkRow=ref(null), unlinkReason=ref(''), unlinkConfirmed=ref(false), shortage=ref(null);
let generation=0;
function resetPreview(){preview.value=null;chosen.value=[];reason.value='';confirmed.value=false;unlinkRow.value=null;unlinkReason.value='';unlinkConfirmed.value=false;}
function invalidate(){generation++;batches.value=[];batchesLoaded.value=false;selected.value='';resetPreview();busy.value=false;uncertain.value=false;error.value='';notice.value='';failed.value=[];shortage.value=null;}
watch(()=>[props.companyId,props.canView],invalidate);onUnmounted(invalidate);
watch(selected,()=>{generation++;resetPreview();busy.value=false;uncertain.value=false;error.value='';failed.value=[];});
const money=(value,currency)=>`${formatCents(toCents(value),currency)} ${currency}`;
const readyRows=computed(()=>(preview.value?.rows||[]).filter(row=>row.status==='ready'));
const canSubmit=computed(()=>!busy.value&&!uncertain.value&&canLink.value&&!!preview.value?.token&&chosen.value.length>0
  &&chosen.value.every(id=>readyRows.value.some(row=>row.line_id===id))&&reason.value.trim().length>=10&&confirmed.value);
function toggle(row,on){
 if(row.status!=='ready'||busy.value)return;
 chosen.value=on?[...new Set([...chosen.value,row.line_id])]:chosen.value.filter(id=>id!==row.line_id);
 confirmed.value=false;
}
async function loadBatches(){
 if(!props.canView||busy.value)return;
 const current=++generation;busy.value=true;error.value='';notice.value='';
 try{
  const result=await props.api('/api/bank-statements/request-links/batches');
  if(current!==generation||!props.canView)return;
  if(!Array.isArray(result?.items))throw Error(tx('Не удалось загрузить список выписок.'));
  batches.value=result.items;batchesLoaded.value=true;canLink.value=result.can_link===true;canUnlink.value=result.can_unlink===true;
  if(!result.items.some(item=>String(item.id)===selected.value))selected.value='';
 }catch(e){if(current===generation)error.value=e.message||tx('Не удалось загрузить список выписок.');}
 finally{if(current===generation)busy.value=false;}
}
async function check(keepMessages=false){
 const batchId=Number(selected.value);
 if(!props.canView||!Number.isInteger(batchId)||batchId<1||(busy.value&&!keepMessages))return;
 const current=++generation;busy.value=true;resetPreview();error.value='';
 if(!keepMessages){notice.value='';failed.value=[];shortage.value=null;}
 try{
  const result=await props.api(`/api/bank-statements/${batchId}/request-links/preview`,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  if(current!==generation||!props.canView)return;
  if(result?.batch_id!==batchId||!Array.isArray(result.rows)||!Array.isArray(result.linked)||typeof result.token!=='string')throw Error(tx('Не удалось проверить выписку.'));
  preview.value=result;canLink.value=result.can_link===true;canUnlink.value=result.can_unlink===true;uncertain.value=false;
 }catch(e){if(current===generation)error.value=e.message||tx('Не удалось проверить выписку.');}
 finally{if(current===generation)busy.value=false;}
}
async function link(){
 if(!canSubmit.value)return;
 const batchId=preview.value.batch_id, current=++generation;busy.value=true;error.value='';notice.value='';failed.value=[];shortage.value=null;
 try{
  const result=await props.api(`/api/bank-statements/${batchId}/request-links/commit`,{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({token:preview.value.token,line_ids:[...chosen.value],reason:reason.value.trim(),confirm:true})});
  if(current!==generation||!props.canView)return;
  if(result?.batch_id!==batchId||!Number.isInteger(result.linked)||!Array.isArray(result.failed))throw Error(tx('Не удалось подтвердить привязку.'));
  notice.value=tx('Привязано заявок: {count}. Остатки не изменились.',{count:result.linked});failed.value=result.failed;
  if(result.linked>0)emit('changed');
  busy.value=false;await check(true);
 }catch(e){
  if(current!==generation)return;
  resetPreview();
  if(!Number.isInteger(e.status)||e.status>=500){uncertain.value=true;error.value=tx('Ответ о привязке не получен. Проверьте выписку заново перед повтором.');}
  else error.value=e.message||tx('Не удалось подтвердить привязку.');
 }finally{if(current===generation)busy.value=false;}
}
function startUnlink(row){if(!canUnlink.value||busy.value||uncertain.value)return;unlinkRow.value=row;unlinkReason.value='';unlinkConfirmed.value=false;}
async function unlink(){
 const row=unlinkRow.value;
 if(!row||!canUnlink.value||busy.value||uncertain.value||!unlinkConfirmed.value||unlinkReason.value.trim().length<10)return;
 const current=++generation;busy.value=true;error.value='';notice.value='';failed.value=[];shortage.value=null;
 try{
  const result=await props.api(`/api/bank-statements/lines/${row.line_id}/request-link/unlink`,{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({request_id:row.request_id,request_version:row.request_version,reason:unlinkReason.value.trim(),confirm:true})});
  if(current!==generation||!props.canView)return;
  if(result?.line_id!==row.line_id||result.status!=='approved')throw Error(tx('Не удалось подтвердить отвязку.'));
  notice.value=tx('Списание отвязано. Заявка {number} снова утверждена.',{number:row.number});
  if(result.funds&&toCents(result.funds.available)<0)shortage.value={amount:result.funds.available,currency:preview.value?.currency||''};
  emit('changed');busy.value=false;await check(true);
 }catch(e){
  if(current!==generation)return;
  resetPreview();
  if(!Number.isInteger(e.status)||e.status>=500){uncertain.value=true;error.value=tx('Ответ об отвязке не получен. Проверьте выписку заново перед повтором.');}
  else error.value=e.message||tx('Не удалось подтвердить отвязку.');
 }finally{if(current===generation)busy.value=false;}
}
</script>

<template>
 <section v-if="canView" class="request-links" :aria-label="tx('Заявки, уже оплаченные банком')">
  <h3>{{tx('Заявки, уже оплаченные банком')}}</h3>
  <p class="sub">{{tx('Банк уже списал деньги, а заявка осталась утверждённой. Привязка закрывает заявку этим списанием. Новая операция не создаётся.')}}</p>
  <div class="bank-fields">
   <button type="button" class="secondary tiny" :disabled="busy" @click="loadBatches">{{tx('Найти выписки')}}</button>
   <label v-if="batches.length">{{tx('Выберите выписку')}}<select v-model="selected" :disabled="busy"><option value="">{{tx('Выберите выписку')}}</option><option v-for="item in batches" :key="item.id" :value="String(item.id)">{{item.account_name}} · {{item.currency}} · {{formatShortDate(item.period_from)}} – {{formatShortDate(item.period_to)}} · {{item.filename}}</option></select></label>
   <button v-if="batches.length" type="button" class="secondary" :disabled="busy||!selected" @click="check()">{{tx(uncertain?N_('Проверить выписку заново'):N_('Проверить выписку'))}}</button>
  </div>
  <p v-if="batchesLoaded&&!batches.length" class="sub">{{tx('Выписок со списаниями для привязки нет.')}}</p>
  <p v-if="error" class="error" role="alert">{{tx(error)}}</p><p v-if="notice" role="status">{{notice}}</p>
  <p v-if="shortage" class="error" role="alert">{{tx('Заявка снова держит резерв. Доступно на счёте: {amount}.',{amount:money(shortage.amount,shortage.currency)})}}</p>
  <ul v-if="failed.length" class="failed"><li v-for="item in failed" :key="item.line_id">{{tx('Не привязана {number}:',{number:item.number})}} {{tx(item.reason)}}</li></ul>
  <template v-if="preview">
   <p v-if="!preview.rows.length&&canLink" class="sub">{{tx('В этой выписке нет списаний, подходящих к утверждённым заявкам.')}}</p>
   <p v-else-if="!preview.rows.length&&!preview.linked.length" class="sub">{{tx('В этой выписке нет списаний, привязанных к заявкам.')}}</p>
   <div v-if="preview.rows.length" class="table-scroll"><table><thead><tr><th></th><th>{{tx('Дата')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Сумма')}}</th><th>{{tx('Заявка')}}</th><th>{{tx('Статья')}}</th><th>{{tx('Состояние')}}</th></tr></thead><tbody>
    <tr v-for="row in preview.rows" :key="`${row.line_id}-${row.request_id}`">
     <td><input v-if="row.status==='ready'" type="checkbox" :aria-label="tx('Выбрать строку')" :checked="chosen.includes(row.line_id)" :disabled="busy||uncertain" @change="toggle(row,$event.target.checked)"></td>
     <td>{{formatShortDate(row.date)}}</td>
     <td>{{row.counterparty}}<small>{{row.counterparty_inn||'—'}} · {{row.document_number}}</small></td>
     <td>{{money(row.amount,preview.currency)}}</td>
     <td>{{row.number}} · {{row.request_counterparty}}<small>{{tx('Утверждена')}}: {{row.approved_on?formatShortDate(row.approved_on):'—'}}</small></td>
     <td>{{row.from_category_name||tx('Не распределено')}} → {{row.category_name}}</td>
     <td><template v-if="row.status==='ready'">{{tx('Можно привязать')}}</template><template v-else>{{tx(row.reason)}}</template></td>
    </tr>
   </tbody></table></div>
   <div v-if="readyRows.length&&canLink" class="review-actions">
    <label>{{tx('Причина привязки (не менее 10 символов)')}}<input v-model="reason" :disabled="busy||uncertain"></label>
    <label class="confirm"><input v-model="confirmed" type="checkbox" :disabled="busy||uncertain||!chosen.length"> {{tx('Подтверждаю: эти списания оплатили выбранные заявки. Второго расхода не будет.')}}</label>
    <button type="button" :disabled="!canSubmit" @click="link">{{tx('Привязать выбранные ({count})',{count:chosen.length})}}</button>
   </div>
   <template v-if="preview.linked.length">
    <h4>{{tx('Уже привязаны')}}</h4>
    <div class="table-scroll"><table><thead><tr><th>{{tx('Дата')}}</th><th>{{tx('Контрагент / документ')}}</th><th>{{tx('Сумма')}}</th><th>{{tx('Заявка')}}</th><th></th></tr></thead><tbody>
     <tr v-for="row in preview.linked" :key="row.line_id">
      <td>{{formatShortDate(row.date)}}</td>
      <td>{{row.counterparty}}<small>{{row.counterparty_inn||'—'}} · {{row.document_number}}</small></td>
      <td>{{money(row.amount,preview.currency)}}</td>
      <td>{{row.number}} · {{row.request_counterparty}}<small v-if="row.before_category_name">{{tx('Статья до привязки')}}: {{row.before_category_name}}</small></td>
      <td><button v-if="canUnlink&&row.can_unlink" type="button" class="secondary tiny" :disabled="busy||uncertain" @click="startUnlink(row)">{{tx('Отвязать от заявки')}}</button></td>
     </tr>
    </tbody></table></div>
    <div v-if="unlinkRow" class="review-actions">
     <p><b>{{tx('Отвязать списание от заявки {number}',{number:unlinkRow.number})}}</b></p>
     <p class="sub">{{tx('Заявка снова станет утверждённой. Списание вернётся в прежнюю статью. Операция банка сохранится.')}}</p>
     <label>{{tx('Причина отвязки (не менее 10 символов)')}}<input v-model="unlinkReason" :disabled="busy||uncertain"></label>
     <label class="confirm"><input v-model="unlinkConfirmed" type="checkbox" :disabled="busy||uncertain"> {{tx('Подтверждаю отвязку списания от заявки.')}}</label>
     <div class="form-actions"><button type="button" class="secondary" :disabled="busy" @click="unlinkRow=null">{{tx('Отмена')}}</button><button type="button" class="danger" :disabled="busy||uncertain||!unlinkConfirmed||unlinkReason.trim().length<10" @click="unlink">{{tx('Отвязать')}}</button></div>
    </div>
   </template>
  </template>
 </section>
</template>

<style scoped>
.request-links{margin-top:20px}.request-links .bank-fields{display:flex;gap:12px;flex-wrap:wrap;align-items:end}.request-links .bank-fields label{display:grid;gap:4px;min-width:170px}
.request-links .table-scroll{margin-top:8px}.request-links td{white-space:normal;overflow-wrap:anywhere;max-width:340px}.request-links small{display:block}
.request-links .review-actions{display:grid;gap:7px;margin-top:10px;max-width:640px}.request-links .review-actions label{display:grid;gap:3px}
.request-links label.confirm{display:flex;gap:8px;align-items:center}.request-links .failed{margin:8px 0;padding-left:18px}.form-actions{display:flex;gap:10px}
</style>
