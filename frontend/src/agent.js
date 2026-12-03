import {createSendState,prepareAttempt,restoredDraft,acceptedDraft,submissionPath} from './send-state.js';
import {request, verifyAccess} from './services/api.js';
import {attachmentCards,bindAttachmentCards,setupWorkspace,takePendingImage} from './agent-workspace.js';
const $=id=>document.getElementById(id);
const escape=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const key=()=>globalThis.crypto?.randomUUID?.()||('local_'+Date.now().toString(36)+Math.random().toString(36).slice(2));
const post=(path,body)=>request('/api/agent'+path,{method:'POST',body:JSON.stringify(body)});
const get=path=>request('/api/agent'+path);
const money=v=>v==null?'暂未测算':'¥'+(v/100).toFixed(2);
const taskNames={brand_setup:'品牌建档 / 更新',content:'普通文案',unit_economics:'单位优惠检查',campaign:'活动策略与文案'};
const stages={collecting:'正在聊需求',analyzing:'正在分析',awaiting_confirmation:'等待你的确认',generating:'正在创作文案',completed:'可以继续调整',blocked:'一起调整方案',failed:'需要重试'};
const names={T001:'茉莉鲜奶茶',T002:'乌龙鲜奶茶',T003:'红茶鲜奶茶'};
const platforms={xiaohongshu:'小红书',douyin:'抖音',wechat_official_account:'微信公众号'};
let task=null,busy=false;
let activeRunId=null;
let selectedAnswers={};
let webSearchOn=localStorage.getItem('agent-web-search')!=='0';
let recognize=null,listening=false,voiceBase='';
const SpeechRecognition=globalThis.SpeechRecognition||globalThis.webkitSpeechRecognition;
function showMicPermissionHelp(){
 $('error').hidden=false;
 const isSecure=location.protocol==='https:'||['localhost','127.0.0.1'].includes(location.hostname);
 $('error').innerHTML='麦克风权限被拒绝，语音输入无法启动。请在地址栏左侧的锁形图标上点击，把「麦克风」权限改为「允许」，然后刷新页面重试。'+(isSecure?'':'<br>注意：非 HTTPS 页面（'+escape(location.hostname)+'）浏览器可能不允许使用麦克风，建议改用 <code>http://127.0.0.1:8000</code> 或 <code>http://localhost:8000</code> 访问。');
}
function saveDraft(value){if(task?.id)sends.saveDraft(task.id,value);}
function toggleWebSearch(){webSearchOn=!webSearchOn;localStorage.setItem('agent-web-search',webSearchOn?'1':'0');const b=$('webSearchToggle');if(b)b.setAttribute('aria-pressed',String(webSearchOn));}
function setupComposer(){
 const toggle=$('webSearchToggle'),mic=$('mic');
 if(toggle){toggle.setAttribute('aria-pressed',String(webSearchOn));toggle.onclick=toggleWebSearch;}
 if(mic){
  mic.onclick=()=>{
   if(!SpeechRecognition){$('error').hidden=false;$('error').textContent='当前浏览器不支持语音输入，请使用 Chrome 或 Edge。';return;}
   if(listening){recognize.stop();return;}
   recognize=new SpeechRecognition();recognize.lang='zh-CN';recognize.continuous=true;recognize.interimResults=true;
   voiceBase=$('message').value;
   recognize.onstart=()=>{listening=true;mic.classList.add('recording');mic.setAttribute('aria-pressed','true');if($('voiceHint'))$('voiceHint').hidden=false;};
   recognize.onend=()=>{listening=false;mic.classList.remove('recording');mic.setAttribute('aria-pressed','false');if($('voiceHint'))$('voiceHint').hidden=true;};
   recognize.onerror=e=>{listening=false;mic.classList.remove('recording');mic.setAttribute('aria-pressed','false');if($('voiceHint'))$('voiceHint').hidden=true;
    if(e.error==='not-allowed'||e.error==='service-not-allowed'){showMicPermissionHelp();return;}
    if(e.error!=='aborted'&&e.error!=='no-speech'){$('error').hidden=false;$('error').textContent='语音识别出现问题：'+e.error+'。已输入的文字仍然保留。';}};
   recognize.onresult=e=>{
    let final='',interim='';
    for(let i=e.resultIndex;i<e.results.length;i++){const t=e.results[i][0].transcript;if(e.results[i].isFinal)final+=t;else interim+=t;}
    if(final)voiceBase+=final;
    // 追加而不覆盖：语音内容拼在原有文字后面，用户之前打字和上一段语音都不受影响。
    $('message').value=voiceBase+interim;
    saveDraft($('message').value);
   };
   try{recognize.start();}catch(e){listening=false;if(e.name==='NotAllowedError'||e.name==='SecurityError'||String(e).includes('not-allowed')){showMicPermissionHelp();}else{$('error').hidden=false;$('error').textContent='语音输入未能启动，请再试一次。';}}
  };
 }
}
const sends=createSendState({getItem:k=>sessionStorage.getItem(k),setItem:(k,v)=>sessionStorage.setItem(k,v),removeItem:k=>sessionStorage.removeItem(k)},()=>fail(Error('浏览器暂时无法保存草稿，当前文字仍保留在页面中；刷新前请复制备份。')));
function fail(e){$('error').hidden=false;$('error').textContent=e.message||String(e);}
function bottom(){if($('chatRoot')?.hidden)return;requestAnimationFrame(()=>{$('scrollArea').scrollTo({top:$('scrollArea').scrollHeight,behavior:'instant'});});}
function setBusy(value){busy=value;const th=$('thinkingText');if(th)th.firstChild.textContent=value&&task?.state?.poster_url?'正在按参考图生成海报':'正在生成';($('chatRoot')||document).querySelectorAll('button:not(#toggleSidebar):not(#mode):not(#settings):not(.close):not(#stopGeneration)').forEach(b=>b.disabled=value||b.dataset.incomplete==='true'||(b.dataset.option!==undefined&&!task?.state.options?.[Number(b.dataset.option)]?.evaluation.result.feasible));$('message').disabled=value;$('thinking').hidden=!value;$('suggestions').hidden=value;if($('stopGeneration')){$('stopGeneration').hidden=!value;$('stopGeneration').disabled=false;}if(value)bottom();document.dispatchEvent(new CustomEvent('workbench:busy',{detail:{busy:value,task}}));}
async function history(){const {conversations}=await get('/conversations');$('history').innerHTML=conversations.map(c=>`<button class="task ${c.id===task?.id?'active':''}" data-id="${escape(c.id)}" title="${escape(c.title||'营销对话')}">${escape(c.title||'营销对话')}<small>${escape(new Date(c.updated).toLocaleDateString())}</small></button>`).join('');$('history').querySelectorAll('button').forEach(b=>{b.disabled=busy;b.onclick=()=>open(b.dataset.id).catch(fail);});}
function period(b){const end=new Date(b.end_date+'T12:00:00');end.setDate(end.getDate()-1);return `${b.start_date} 至 ${end.getFullYear()}-${String(end.getMonth()+1).padStart(2,'0')}-${String(end.getDate()).padStart(2,'0')}（含）`;}
function strategyCard(strategy,s){
 const r=strategy.evaluation.result,b=strategy.brief,current=strategy.id===s.strategy?.id;
 const ready=current&&(strategy.status==='proposed'||(s.stage==='failed'&&!s.artifacts.some(a=>a.strategy_id===strategy.id&&!a.stale)));
 const offer=b.offer.type==='none'?'原价推广':(b.offer.type==='second_cup_discount'?'第二杯':'每杯')+(b.offer.pay_bps/1000)+'折';
 return `<section ${current?'id="strategy"':''} class="card ${r.incremental_contribution_minor<0?'warning':''} ${current?'':'stale'}"><div class="row"><h2>活动方案 · v${strategy.version}</h2><span class="pill">${!current?'历史方案':strategy.status==='approved'?'已确认':'待确认'}</span></div><p class="facts">${escape(strategy.product_name||names[b.sku_id])} · ${escape(platforms[b.platform])}\n${escape(period(b))}\n${escape(offer)} · 同款同规格，不叠加优惠</p><div class="metrics"><div class="metric"><small>平均每杯贡献收益</small><strong>${money(r.average_contribution_minor)}</strong></div><div class="metric"><small>活动增量贡献</small><strong>${money(r.incremental_contribution_minor)}</strong></div></div>${r.incremental_contribution_minor<0?'<p class="risk">按当前销量假设，这次活动可能不如不促销。可以考虑缩小优惠或减少支出。</p>':''}<p class="prose">${escape(strategy.rationale)}</p><details><summary>看看测算依据和活动细则</summary><p>预算上限 ${money(b.budget_minor)}；预计支出 ${money(b.spend_minor)}；销量假设 ${b.scenario_qty??'未提供'} 杯；参与第二杯优惠 ${b.promotion_pairs??'未提供'} 组。</p><p>情景增量 ROI：${r.incremental_roi==null?'未计算':(r.incremental_roi*100).toFixed(1)+'%'}。门店自提，${b.offer.type==='second_cup_discount'?'同单每两杯重复配对，未配对单杯原价；':''}不叠加优惠。</p><ul>${[...strategy.evaluation.assumptions,...(strategy.risks||[])].map(a=>'<li>'+escape(a)+'</li>').join('')}</ul>${(r.candidates||[]).length?'<p>保持相同销量假设的候选折扣：</p>'+r.candidates.map(c=>`<p>支付原价 ${c.pay_bps/100}%：平均贡献 ${money(c.average_contribution_minor)}，增量贡献 ${money(c.incremental_contribution_minor)}。</p>`).join(''):''}</details>${ready?'<button class="primary" id="confirm">这个方案可以，帮我写文案</button>':''}</section>`;
}
function artifactEvidence(a){
 const sources=(a.source_refs||[]).map(id=>task.attachments?.find(x=>x.payload.document_id===id)?.payload.filename||('已确认品牌资料 · '+id.slice(0,8)));
 return `<details><summary>查看依据与检查结果</summary><p>${a.kind==='content'?'普通文案：使用已确认品牌事实，不含优惠承诺。':`依据已确认策略 v${a.strategy_version}；交易条件${a.validation?.terms_match?'已核对':'待核对'}。`}</p><p>商品事实：${escape(sources.join('、')||'已确认商品目录')}。</p><p>写作参考：${(a.retrieval?.marketing_refs||[]).length} 条；品牌偏好：${(a.retrieval?.memory_refs||[]).length} 条。参考案例仅用于写作结构。</p><p class="note">语义与品牌表达仍需人工复核，当前没有自动证明每句话准确。</p></details>`;
}
function posterImage(a){
 // 后端 image provider 返回三种格式：url / png(base64) / svg+xml(mock 占位)。
 const img=a.image||{};
 let src='';
 if(img.format==='url'&&img.url)src=img.url;
 else if(img.base64){
  const mime=img.format==='svg+xml'?'image/svg+xml':(img.format==='png'?'image/png':'image/jpeg');
  src=`data:${mime};base64,${img.base64}`;
 }
 if(!src)return '<p class="note">海报图片未返回，请重试。</p>';
 const zoom=img.format==='url'&&img.url?`<a class="poster-zoom" href="${escape(img.url)}" target="_blank" rel="noopener">查看原图 ↗</a>`:'';
 return `<figure class="poster-figure ${img.mock?'mock':''}"><img src="${escape(src)}" alt="${escape(a.title||'产品海报')}" loading="lazy"><figcaption>${img.mock?'<span class="note">离线占位图 · 配置生图密钥后出真实图片</span>':zoom}</figcaption></figure>`;
}
function artifactCard(a){
 if(a.kind==='poster'){
  const pts=(a.points||'').split(/[；;]/).map(x=>x.trim()).filter(Boolean);
 const ptList=pts.length?`<div class="points-list">${pts.map((p,i)=>`<span class="point-chip"><b>${String.fromCharCode(65+i)}</b>${escape(p)}</span>`).join('')}</div><details class="points-more"><summary>补充卖点，重新生成</summary><p class="note">直接在下方输入框写，例如：加一条“低卡低糖”，我再按新卖点出图。</p></details>`:'';
 return `<section class="card artifact poster-card ${a.stale?'stale':''}" data-artifact="${escape(a.id)}"><div class="row"><h2>产品海报</h2><span class="pill">v${a.version}${a.stale?' · 历史版本':''}</span></div><h3>${escape(a.title)}</h3>${posterImage(a)}${ptList}${a.prompt?'<details><summary>查看生图提示词</summary><p class="prose">'+escape(a.prompt)+'</p></details>':''}</section>`;
 }
 return `<section class="card artifact ${a.stale?'stale':''}" data-artifact="${escape(a.id)}"><div class="row"><h2>为你准备的文案</h2><span class="pill">v${a.version}${a.stale?' · 历史版本':''}</span></div><h3>${escape(a.title)}</h3><div class="prose">${escape(a.body)}</div>${artifactEvidence(a)}<button class="copy" data-copy="${escape(a.id)}">复制文案</button></section>`;
}
// 卖点多选 + 模板/风格单选：把「模板A. …」「A./B.」渲染成单选、「卖点·X」渲染成可勾选按钮
// （点击点亮/取消、不发送），末尾追加「确定」按钮，点「确定」才把勾选内容拼接成一条消息发出去。
// 「就用这些卖点 / 就用默认卖点写」等是动作按钮，点一下即发送。
let selectedPoints=[];
let selectedStyle=null;
let selectedTemplate=null;
function renderSuggestions(list){
 const box=$('suggestions');if(!box)return;
 // 分类：模板X./字母选项（单选）；卖点·X → 多选；其余 → 点即发送。
 const templateItems=list.filter(t=>/^模板[A-H][.．、]/.test(t));
 const styleItems=list.filter(t=>!templateItems.includes(t)&&/^[A-H][.．、]\s*/.test(t));
 const pointItems=list.filter(t=>t.startsWith('卖点·'));
 const actionItems=list.filter(t=>!templateItems.includes(t)&&!styleItems.includes(t)&&!pointItems.includes(t));
 // 清理已不在列表里的勾选状态。
 selectedPoints=selectedPoints.filter(p=>pointItems.includes(p));
 if(selectedStyle&&!styleItems.includes(selectedStyle))selectedStyle=null;
 if(selectedTemplate&&!templateItems.includes(selectedTemplate))selectedTemplate=null;
 const templateHtml=templateItems.map(t=>`<button type="button" class="sug-point sug-template ${selectedTemplate===t?'on':''}" aria-pressed="${selectedTemplate===t}">${escape(t)}</button>`).join('');
 const styleHtml=styleItems.map(t=>`<button type="button" class="sug-point sug-style ${selectedStyle===t?'on':''}" aria-pressed="${selectedStyle===t}">${escape(t)}</button>`).join('');
 const pointHtml=pointItems.map(t=>`<button type="button" class="sug-point ${selectedPoints.includes(t)?'on':''}" aria-pressed="${selectedPoints.includes(t)}">${escape(t)}</button>`).join('');
 const actionHtml=actionItems.map(t=>`<button type="button" class="sug-other">${escape(t)}</button>`).join('');
 const selCount=(selectedTemplate?1:0)+(selectedStyle?1:0)+selectedPoints.length;
 const confirmHtml=(templateItems.length||styleItems.length||pointItems.length)?`<button type="button" class="sug-confirm">确定${selCount?`（已选 ${selCount} 项）`:''}</button>`:'';
 box.innerHTML=templateHtml+styleHtml+pointHtml+actionHtml+confirmHtml;
 // 模板：单选（点新的取消旧的）。
 box.querySelectorAll('.sug-template').forEach(b=>b.onclick=()=>{
  const t=b.textContent;selectedTemplate=selectedTemplate===t?null:t;
  box.querySelectorAll('.sug-template').forEach(x=>{x.classList.toggle('on',x.textContent===selectedTemplate);x.setAttribute('aria-pressed',String(x.textContent===selectedTemplate));});
  updateConfirmCount();
 });
 // 风格：单选（点新的取消旧的）。
 box.querySelectorAll('.sug-style').forEach(b=>b.onclick=()=>{
  const t=b.textContent;selectedStyle=selectedStyle===t?null:t;
  box.querySelectorAll('.sug-style').forEach(x=>{x.classList.toggle('on',x.textContent===selectedStyle);x.setAttribute('aria-pressed',String(x.textContent===selectedStyle));});
  updateConfirmCount();
 });
 // 卖点：多选（点一下切换，点一个亮一个）。
 box.querySelectorAll('.sug-point:not(.sug-style):not(.sug-template)').forEach(b=>b.onclick=()=>{
  const t=b.textContent;const i=selectedPoints.indexOf(t);
  if(i>=0)selectedPoints.splice(i,1);else selectedPoints.push(t);
  b.classList.toggle('on',selectedPoints.includes(t));b.setAttribute('aria-pressed',String(selectedPoints.includes(t)));
  updateConfirmCount();
 });
 // 动作按钮：点即发送。
 box.querySelectorAll('.sug-other').forEach(b=>b.onclick=()=>send('message',{text:b.textContent}));
 // 确定：把勾选的模板 + 风格 + 卖点拼成一条发出去。
 const cf=box.querySelector('.sug-confirm');
 function updateConfirmCount(){if(cf)cf.textContent=`确定${((selectedTemplate?1:0)+(selectedStyle?1:0)+selectedPoints.length)?`（已选 ${(selectedTemplate?1:0)+(selectedStyle?1:0)+selectedPoints.length} 项）`:''}`;}
 if(cf)cf.onclick=()=>{
  const parts=[...((selectedTemplate?[selectedTemplate]:[])),...((selectedStyle?[selectedStyle]:[])),...selectedPoints];
  if(!parts.length)return;
  send('message',{text:parts.join(' ')});selectedPoints=[];selectedStyle=null;selectedTemplate=null;
 };
}
function render(){
 const s=task.state;$('stage').textContent=stages[s.stage]||s.stage;
 Object.entries(task.catalog||{}).forEach(([id,p])=>names[id]=p.name);
 $('brandLabel').textContent=s.brief.brand_id?(task.brand_name||'品牌工作空间')+' · 本地开发版':s.demo_mode?'模拟门店 · 本地开发版':'新品牌 · 从对话开始';
 $('dataNote').textContent=s.brief.brand_id?'使用已确认的品牌资料与用户经营数据；缺失项需补充，收益仅为情景测算。':s.demo_mode?'当前使用模拟商品与经营数据。收益测算基于假设，活动方案由你确认。':'上传品牌介绍、菜单或商品说明，我会整理并询问缺项，确认后建立知识库。';
 const strategies=new Map([...s.strategies,...(s.strategy?[s.strategy]:[])].map(x=>[x.id,x]));
 const artifacts=new Map(s.artifacts.map(x=>[x.id,x])),seenStrategies=new Set(),seenArtifacts=new Set();
  const messages=s.messages.map((m,mi)=>{
   let cards='';
   if(m.sales){const x=m.sales.result;cards+=`<section class="card"><h2>经营数据概览</h2><p class="note">${m.sales.data_kind==='synthetic'?'示例数据':'用户确认的经营资料'} · 历史变化不证明原因</p>${x.metrics.map(v=>`<p>${escape(v.name)}：上期 ${v.previous_qty??'未知'} 杯 → 本期 ${v.current_qty??'未知'} 杯${v.change_ratio==null?'':'（'+(v.change_ratio*100).toFixed(1)+'%）'}</p>`).join('')}<details><summary>统计范围与数据依据</summary><p>${escape(x.previous_period.join(' 至 '))}；${escape(x.current_period.join(' 至 '))}（结束日期不含）</p><p>${escape(m.sales.warnings.join('；'))}</p></details></section>`;}
   if(m.strategy_ref&&strategies.has(m.strategy_ref)&&!seenStrategies.has(m.strategy_ref)){cards+=strategyCard(strategies.get(m.strategy_ref),s);seenStrategies.add(m.strategy_ref);}
   if(m.artifact_ref&&artifacts.has(m.artifact_ref)&&!seenArtifacts.has(m.artifact_ref)){cards+=artifactCard(artifacts.get(m.artifact_ref));seenArtifacts.add(m.artifact_ref);}
   // 空回复（纯产出物轮次）不渲染气泡，只看下面的卡片。
   if(m.role==='assistant'&&!(m.content||'').trim()&&!cards)return '';
   const bubbleImg=m.poster_url?`<img class="msg-img" src="${escape(m.poster_url)}" alt="参考图">`:'';
   const textHtml=(m.content||'').trim()||bubbleImg?`<div class="message-text">${bubbleImg}${escape(m.content)}</div>`:'';
   return `<article class="message ${m.role==='user'?'user':'assistant'}"><span class="avatar">✳</span><div class="message-content"><div class="message-name">${m.role==='user'?'你':'营销助手'}</div>${textHtml}${cards}</div></article>`;
 }).filter(Boolean);
 let legacy='';if(s.strategy&&!seenStrategies.has(s.strategy.id))legacy+=strategyCard(s.strategy,s);
 for(const a of s.artifacts)if(!seenArtifacts.has(a.id))legacy+=artifactCard(a);
 if(legacy)messages.push(`<article class="message assistant"><span class="avatar">✳</span><div class="message-content">${legacy}</div></article>`);
 const options=(s.options||[]).length?`<section class="card option-group"><h3>选一个优惠方案</h3><div class="option-row">${(s.options||[]).map((o,i)=>`<button type="button" class="option-chip ${o.evaluation.result.feasible?'':'disabled'}" data-option="${i}" ${o.evaluation.result.feasible?'':'disabled'}><strong>${escape(o.name)}</strong><small>每杯贡献 ${money(o.evaluation.result.average_contribution_minor)}</small></button>`).join('')}</div></section>`:'';
 const q=s.input_request;
 const savedKey=q?'agent-batch:'+task.id+':'+q.id:null;
 try{selectedAnswers=savedKey?JSON.parse(sends.read(savedKey)||'{}'):{};}catch{selectedAnswers={};}
 const questions=q?(q.questions?.length?q.questions:[{id:q.id,question:q.question,fields:q.fields,choices:q.choices||[]}]):[];
 const choiceQuestions=questions.filter(item=>item.choices.length);
 const question=(q&&choiceQuestions.length)?`<section class="card" id="inputRequest" aria-label="一起确认"><h2>选一下就行 ${choiceQuestions.length} 件事</h2>${choiceQuestions.map((item)=>`<div class="question-item"><p><strong>${escape(item.question)}</strong></p><div>${item.choices.map(c=>`<button type="button" data-question="${escape(item.id)}" data-answer="${escape(c.id)}" aria-pressed="${selectedAnswers[item.id]?.choice_id===c.id}">${escape(c.label)}</button>`).join('')}</div></div>`).join('')}<button id="submitBatch" class="primary">提交本组回答</button></section>`:'';
 const summary=s.brief.brand_id?`<details class="card task-summary" ${s.brief.sku_id?'open':''}><summary>${escape(taskNames[s.brief.task_kind]||'当前任务')} · ${escape(task.brand_name||'品牌资料整理中')}</summary><p>${escape(s.brief.goal)} · ${escape(platforms[s.brief.platform]||'平台待定')}</p><p>已选择商品：${escape(names[s.brief.sku_id]||'待确定')}${task.catalog?.[s.brief.sku_id]?.spec?' · '+escape(task.catalog[s.brief.sku_id].spec):''}；${s.strategy?'策略 v'+s.strategy.version:'尚未确认策略'}</p></details>`:'';
 const u=s.unit_result?.result;
 const unit=u?`<section class="card" id="unitResult"><h2>单位优惠检查</h2><div class="metrics"><div class="metric"><small>同单两杯收入</small><strong>${money(u.pair_revenue_minor)}</strong></div><div class="metric"><small>同单两杯变动成本</small><strong>${money(u.pair_variable_cost_minor)}</strong></div><div class="metric"><small>同单两杯贡献收益</small><strong>${money(u.pair_contribution_minor)}</strong></div><div class="metric"><small>平均每杯贡献</small><strong>${money(u.average_contribution_minor)}</strong></div></div><p>${u.feasible===null?'未指定最低标准，仅展示计算结果':u.feasible?'达到已提供的最低贡献标准':'未达到当前约束'}</p><p>${escape((u.violations||[]).join('；'))}</p><p class="note">贡献扣除变动成本，不等于净利润；不预测活动销量。</p><details><summary>查看假设和来源</summary><p>${escape(s.unit_result.assumptions.join('；'))}</p></details></section>`:'';
 $('messages').innerHTML=summary+messages.join('')+unit+options+question;
 $('message').placeholder='告诉我下一步想做什么…';
 document.querySelectorAll('[data-question]').forEach(b=>b.onclick=()=>{
  const id=b.dataset.question,choice=b.dataset.answer;
  if(selectedAnswers[id]?.choice_id===choice)delete selectedAnswers[id];else selectedAnswers[id]={choice_id:choice};
  sends.write(savedKey,JSON.stringify(selectedAnswers));
  document.querySelectorAll('[data-question]').forEach(x=>x.setAttribute('aria-pressed',String(selectedAnswers[x.dataset.question]?.choice_id===x.dataset.answer)));
 });
 if($('submitBatch'))$('submitBatch').onclick=()=>$('chat').requestSubmit();
 if(s.brief.brand_id&&s.artifacts.length&&s.brief.style&&s.brief.style!=='自然、简洁，不夸大功效'&&!(s.brand_context?.memories||[]).some(m=>m.kind==='tone'&&m.content===s.brief.style)){
  $('messages').insertAdjacentHTML('beforeend','<section class="card"><p>当前表达偏好：'+escape(s.brief.style)+'</p><button id="rememberStyle">确认将此风格保存为品牌长期偏好</button><p class="note">仅在点击确认后保存；可在品牌管理中修改或删除。</p></section>');
  $('rememberStyle').onclick=async()=>{setBusy(true);try{await post('/conversations/'+task.id+'/remember-style',{expected_revision:task.revision});await load();}catch(e){fail(e);}finally{setBusy(false);}};
 }
 bindAttachmentCards();
 document.querySelectorAll('[data-option]').forEach(b=>b.onclick=()=>{const o=s.options[Number(b.dataset.option)];if(o.evaluation.result.feasible)send('message',{text:'选择'+o.name,patch:{offer:o.offer}});});
 if($('confirm'))$('confirm').onclick=()=>send('confirm',{strategy_id:s.strategy.id,strategy_version:s.strategy.version});
 document.querySelectorAll('[data-copy]').forEach(b=>b.onclick=async()=>{try{const a=artifacts.get(b.dataset.copy);await navigator.clipboard.writeText(a.title+'\n\n'+a.body);b.textContent='已复制';}catch(e){fail(e);}});
 renderSuggestions(s.suggestions||[]);
 renderRecovery();setBusy(busy);bottom();document.dispatchEvent(new CustomEvent('workbench:task',{detail:task}));
}
async function load(){task=await get('/conversations/'+task.id);render();await history();}
async function poll(runId){for(;;){const run=await get('/runs/'+runId);if(['succeeded','failed','cancelled'].includes(run.status)){await load();if(run.status==='failed')fail(Error(run.error));return;}await new Promise(r=>setTimeout(r,800));}}
function renderRecovery(){
 $('sendRecovery')?.remove();
 const a=task?.id?sends.attempt(task.id):null;if(!a)return;
 const accepted=a.state==='accepted',rejected=a.state==='rejected';
 // 正常发送成功后不显示提示卡；只有轮询失败、结果未取回时才保留恢复入口。
 if(accepted&&!a.pollFailed)return;
 const box=document.createElement('section');box.id='sendRecovery';box.className='card warning';
 box.innerHTML='<p>'+ (accepted?'消息已接收，但执行结果暂未取到。无需重复发送，可重新检查执行结果。':rejected?'本次提交未被接收，草稿已保留。请核对最新问题后修改或重新发送。':'上次发送结果尚未确认，草稿和原请求已保留。先检查接收状态，避免重复发送。')+'</p>'+(a.payload.text?'<p class="prose">'+escape(a.payload.text)+'</p>':'')+(!rejected?'<button id="checkSubmission">'+(accepted?'查看执行结果':'检查接收状态')+'</button>':'');
 $('chat').before(box);
 if(!rejected)$('checkSubmission').onclick=()=>recoverSubmission(false);
 if(a.state==='unknown'&&a.checkedAbsent){const button=document.createElement('button');button.textContent='按原内容重试';button.onclick=()=>recoverSubmission(true);box.append(button);}
}
function saveAttempt(a){sends.saveAttempt(task.id,a);renderRecovery();}
function acceptAttempt(a,runId){
 a.state='accepted';a.runId=runId;a.pollFailed=false;saveAttempt(a);
 $('message').value=acceptedDraft($('message').value,a);sends.saveDraft(task.id,$('message').value);
 if(a.action==='answer'&&a.payload.question_id){sends.write('agent-batch:'+task.id+':'+a.payload.question_id,null);selectedAnswers={};}
}
async function finishAttempt(a){
 try{await poll(a.runId);}
 // 已接收但轮询失败：保留 run 记录，并显示“查看执行结果”恢复入口。
 catch(e){a.pollFailed=true;saveAttempt(a);throw e;}
 sends.clearAttempt(task.id);renderRecovery();
}
async function cancelActive(){
 if(!activeRunId)return;
 const runId=activeRunId;activeRunId=null;
 // 立即复位 UI：停止按钮点击后马上恢复输入框，不等后端响应。
 setBusy(false);
 try{await post('/runs/'+runId+'/cancel');}catch{}
 // 取消后重新拉取一次会话状态，确认后端已把 run 标记为 cancelled。
 try{await load();}catch{}
 setBusy(false);
}
async function recoverSubmission(retry=false){
 if(busy||!task)return;const a=sends.attempt(task.id);if(!a||a.state==='rejected')return;
 setBusy(true);
 try{
  if(a.state!=='accepted'){
   const receipt=await get('/conversations/'+task.id+'/submissions/'+encodeURIComponent(a.payload.request_id));
   if(receipt.found)acceptAttempt(a,receipt.run_id);
   else if(retry){await transmitAttempt(a);return;}
   else{a.state='unknown';a.checkedAbsent=true;saveAttempt(a);return;}
  }
  await finishAttempt(a);
 }catch(e){fail(e);}
 finally{setBusy(false);renderRecovery();}
}
async function open(id){
 if(busy){if(task?.id===id)return;throw Error('当前对话仍在执行。可以浏览资料，完成后再切换对话。');}
 const previous=task;if(task?.id)sends.saveDraft(task.id,$('message').value);setBusy(true);
 try{
  task={id};$('message').value=sends.draft(id);document.body.classList.remove('sidebar-open');await load();localStorage.setItem('marketing-agent-task',id);
  const a=sends.attempt(id);
  if(a&&a.state!=='rejected'){
   if(a.state==='accepted'){acceptAttempt(a,a.runId);await finishAttempt(a);}
   else{a.state='unknown';saveAttempt(a);$('message').value=restoredDraft($('message').value,a);sends.saveDraft(id,$('message').value);}
  }else if(task.active_run)await poll(task.active_run);
 }catch(e){if(!task?.state&&previous?.state){task=previous;$('message').value=sends.draft(previous.id);render();}throw e;}
 finally{setBusy(false);renderRecovery();}
}
async function transmitAttempt(a){
 a.state='submitting';saveAttempt(a);
 try{
   const result=await post('/conversations/'+task.id+'/'+submissionPath(a.action),a.payload);
   if(typeof result?.run_id!=='string'||!result.run_id)throw Error('未收到有效接收记录，请先检查发送状态。');
   activeRunId=result.run_id;acceptAttempt(a,result.run_id);
 }catch(e){
  // 4xx rejects this operation; a lost/5xx response cannot prove non-acceptance.
  a.state=e.status>=400&&e.status<500?'rejected':'unknown';a.checkedAbsent=false;saveAttempt(a);
  $('message').value=restoredDraft($('message').value,a);sends.saveDraft(task.id,$('message').value);
  fail(e);try{await load();}catch{}return;
 }
 // Poll failure is different from a failed POST: keep the accepted receipt.
 try{await finishAttempt(a);}catch(e){fail(e);}
}
async function send(action,body){
 if(busy||!task||action==='message'&&!body.text?.trim())return;
 if(action==='message')body={...body,web_search:webSearchOn};
 const pending=sends.attempt(task.id);
 if(pending&&pending.state!=='rejected'){renderRecovery();fail(Error('请先检查上次发送的接收状态，再继续发送。'));return;}
 $('error').hidden=true;
 // Persist input before generating an ID or making a request. Never clear optimistically.
  const draft=$('message').value;sends.saveDraft(task.id,draft||body.text||'');
  // 乐观上屏：用户发出的消息立即显示，不等待后端返回（尤其生图/生文案等待期间，不再"隐藏"）。
  if(action==='message'&&body.text?.trim()){
    if(!task.state.messages.some(m=>m.role==='user'&&m.content===body.text&&!m.__optimistic)){
      const opt={role:'user',content:body.text,at:new Date().toISOString(),__optimistic:true};
      task.state.messages.push(opt);
    }
    render();
  }
  let a;try{a=prepareAttempt(action,{...body,request_id:key(),expected_revision:task.revision},draft,selectedAnswers);}catch(e){fail(e);return;}
  saveAttempt(a);setBusy(true);
  try{await transmitAttempt(a);}
  finally{activeRunId=null;setBusy(false);renderRecovery();if(!$('chatRoot')?.hidden)$('message').focus();bottom();}
}
$('chat').onsubmit=e=>{e.preventDefault();const text=$('message').value.trim();const q=task?.state.input_request;
 // 有待发参考图：优先作为海报请求发出（文字作为商品/风格说明，可为空）。
 const pimg=takePendingImage();
 if(pimg){
  send('message',{text:text||'用这张参考图的构图和风格生成海报',poster_url:pimg.dataURL});
  $('message').value='';
  return;
 }
 if(q&&(Object.keys(selectedAnswers).length||text)){
  if(!Object.keys(selectedAnswers).length){send('message',{text});return;}
  send('answer',{question_id:q.id,...(q.questions?.length?{answers:selectedAnswers}:{choice_id:Object.values(selectedAnswers)[0]?.choice_id}),text});
 }else if(text)send('message',{text});};
$('message').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('chat').requestSubmit();}};
$('newTask').onclick=async()=>{if(busy)return;setBusy(true);try{const created=await post('/conversations',{brand_id:task?.state.brief.brand_id||null,demo:!!task?.state.demo_mode});setBusy(false);await open(created.id);$('message').focus();}catch(e){fail(e);}finally{setBusy(false);}};
$('toggleSidebar').onclick=()=>{if(innerWidth<=700){document.body.classList.toggle('sidebar-open');document.body.classList.remove('sidebar-hidden');}else document.body.classList.toggle('sidebar-hidden');};
$('scrollArea').onclick=()=>{if(innerWidth<=700)document.body.classList.remove('sidebar-open');};
$('settings').onclick=$('mode').onclick=()=>$('connection').showModal();
async function initialize({taskId=null,createIfMissing=true}={}){try{
 const c=await get('/config'),live=c.mode==='llm';$('mode').textContent=live?'已配置模型':'未连接模型 · 演示';$('mode').classList.toggle('connected',live);
 $('connectionStatus').textContent=live?'当前使用已配置的模型进行对话和工具决策；经营数据取决于所选品牌，来源会在结果中标明。':'当前没有启用真实模型，仅能识别有限的演示表达。配置密钥后才能测试完整的自然语言理解。';
 $('settings').textContent=live?'模型连接设置':'连接模型';$('access').hidden=true;$('error').hidden=true;
 const previous=taskId||new URLSearchParams(location.search).get('task')||localStorage.getItem('marketing-agent-task');if(previous){try{await open(previous);return;}catch(e){if(e.status!==404)throw e;}}
 if(!createIfMissing)return;
 const created=await post('/conversations',{});await open(created.id);
 }catch(e){if(e.status===403){$('access').hidden=false;$('connection').showModal();}fail(e);}}
$('unlock').onclick=async()=>{try{await verifyAccess($('accessKey').value);$('connection').close();await initialize();}catch(e){fail(e);}};
setupWorkspace({getTask:()=>task,load,open,fail,setBusy,isBusy:()=>busy,resumeAttachment:()=>send('message',{text:'继续补资料'})});
setupComposer();
$('stopGeneration')?.addEventListener('click',()=>{cancelActive();});
export {initialize as initializeAgent,open as openAgent};
export const currentAgent=()=>({task,busy});
// 参考图生图：把参考图（dataURL）+ 商品说明作为消息发出，海报 Agent 会反向解析参考图构图/风格后生成海报。
export async function sendPosterWithReference(text, dataURL){
 if(!task){throw Error('请先开启一段对话。');}
 if(!text?.trim()){throw Error('请说明海报的主体商品（如「主体换成抹茶丝绒拿铁」）。');}
 await send('message',{text,poster_url:dataURL});
}
export function prefillAgent(value){if(!task?.state)return;$('message').value=value;sends.saveDraft(task.id,value);if(!$('chatRoot')?.hidden)$('message').focus();}
export async function createAgent(brandId=null,{demo=false,skuId=null,text=''}={}){if(busy)throw Error('请等待当前任务完成后再开启另一段对话。');setBusy(true);let created;try{created=await post('/conversations',{brand_id:brandId,demo,sku_id:skuId});}finally{setBusy(false);}await open(created.id);if(text)prefillAgent(text);return created;}
$('message').addEventListener('input',()=>{if(task?.id)sends.saveDraft(task.id,$('message').value);});
