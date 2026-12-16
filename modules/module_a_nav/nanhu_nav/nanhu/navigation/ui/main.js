import {icon,decorate} from './icons.js'
import {diagnostics,reflect} from './field.js'
import {createDesk} from './mapdesk.js'
import {background,bindMap,draw,locate,magnify,setTool} from './map.js'

const el = id => document.getElementById(id)
const modal = el('modal')
const source = {map:'原图点位',pin:'地图标点',record:'录制点位'}
const phases = {idle:'模拟待命',moving:'模拟行进中',waiting:'等待确认',arrival:'已到达',paused:'已暂停',hold:'等待人工复核',charging:'自动回充'}
const buttons = (action,label,symbol='',kind='btn',extra='') =>
  `<button type="button" class="${kind}" data-action="${action}" ${extra}>${symbol?icon(symbol):''}${label}</button>`
const tools = (action,title,symbol,extra='')=>buttons(action,'',symbol,'mini',`aria-label="${title}" title="${title}" ${extra}`)
const esc = value => String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const two = num => String(num).padStart(2,'0')
const options = (list,value)=>list.map(([key,label])=>`<option value="${esc(key)}" ${key===value?'selected':''}>${esc(label)}</option>`).join('')
const checked = flag=>flag?'checked':''
const route = ()=>doc.routes.find(item=>item.id===routeId)
const point = id=>doc.points.find(item=>item.id===id)
const current = ()=>route().stops[step]
const unlocked = ()=>status.phase==='idle' && connected
const cue = ()=>current()[tab]
const defaultCue = ()=>({text:'',media:'',face:'',gesture:''})
const newStop = id=>({point:id,travel:defaultCue(),arrival:defaultCue(),wait:0,manual:false,afterSpeech:false})
let doc, version, status, mapKey, routeId, step=0, selected, tab='arrival', library=false
let dirty=false, connected=false, busy=false, toastTimer, dragging, requestSeq=0, editSeq=0
let maps=[], mode='saved'
const desk=createDesk({api,dialog,buttons,esc,download,editor:()=>({dirty,version,key:mapKey,doc,status,selected})})
let narrate=false
const voiceEngine=window.speechSynthesis
const localVoice=()=>voiceEngine?.getVoices().find(entry=>entry.localService&&entry.lang.startsWith('zh'))
localVoice()

function speak(text) {
  const voice=localVoice()
  if (!voice) throw new Error('未找到本机中文语音包，无法离线试听。')
  const words=new SpeechSynthesisUtterance(text)
  words.lang=voice.lang
  words.voice=voice
  words.onerror=event=>{
    if (!['canceled','interrupted'].includes(event.error)) toast('播放中断，请检查本机语音。',true)
  }
  voiceEngine.cancel()
  voiceEngine.speak(words)
}

async function api(path, data, method='POST') {
  const response=await fetch('/api/'+path,data===undefined?{}:{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
  const result=await response.json()
  if (!response.ok) throw new Error(result.detail || '请求失败，请检查配置。')
  return result
}

function toast(text,error=false) {
  clearTimeout(toastTimer)
  el('toast').textContent=text
  el('toast').hidden=false
  el('toast').classList.toggle('error',error)
  toastTimer=setTimeout(()=>el('toast').hidden=true,error?5200:2800)
}

function dialog(name,title,content) {
  modal.dataset.panel=name
  modal.querySelector('h2').textContent=title
  el('contents').innerHTML=content
  if (!modal.open) modal.showModal()
}

function mark(change=true) {
  editSeq++
  dirty=change
  el('saved').textContent=dirty?'未保存':mode==='saved'?'已保存':'示例配置'
  el('saved').classList.toggle('dirty',dirty)
}

function choose(id,index=-1) {
  selected=id
  step=index<0?route().stops.findIndex(item=>item.point===id):index
  tab='arrival'
  render()
}

function selectRoute(id) {
  routeId=id
  library=!route().stops.length
  const first=route().stops[0]
  choose(first?.point || doc.home,first?0:-1)
}

async function openDoc(data,key) {
  await background(data)
  doc=data
  mapKey=key
  el('mapName').textContent=doc.map.name
  selectRoute(doc.routes[0].id)
  mark(false)
  refreshStatus(status)
}

async function reload(key='') {
  const result=await api('workspace'+(key?'?key='+encodeURIComponent(key):''))
  version=result.version
  maps=result.maps
  status=result.status
  connected=true
  mode=version?'saved':'example'
  await openDoc(result.doc,result.selected)
}

function render() {
  el('routeName').textContent=route().name
  draw(doc,route(),selected,choose)
  renderList()
  inspector()
  refreshStatus(status)
}

function summary(item) {
  const parts=[]
  if (item.arrival.text || item.arrival.media) parts.push('到点播报')
  if (item.wait) parts.push('停留 '+item.wait+' 秒')
  if (item.manual) parts.push('人工确认')
  if (!parts.length) parts.push('直接通过')
  return parts.join(' · ')
}

function renderList() {
  document.querySelectorAll('.left .tabs button').forEach(btn=>btn.classList.toggle('active',btn.dataset.action===(library?'library':'steps')))
  const stops=route().stops
  if (library) {
    el('listTitle').innerHTML=`<div class="search">${icon('search')}<input id="search" placeholder="搜索 ${doc.points.length} 个点位" aria-label="搜索点位"></div>`
    filterPoints('')
    el('leftBase').innerHTML=buttons('pin','地图新增点位','plus','btn outline wide')
    return
  }
  el('listTitle').innerHTML=`<div class="heading"><b>路线站点 <em>${stops.length}</em></b>${buttons('library','添加','plus','link')}</div>`
  el('list').innerHTML=stops.map((item,index)=>{
    const target=point(item.point)
    return `<div class="station ${step===index?'chosen':''}" draggable="true" data-step="${index}">
      <span class="grip" title="拖动排序">${icon('grip')}</span>
      <button data-action="select" class="stationText"><span class="number">${two(index+1)}</span>
        <span><strong>${esc(target.name)}</strong><small>${esc(summary(item))}</small></span></button>
      ${tools('stepMenu','站点操作','more')}</div>`
  }).join('')+buttons('library','添加站点','plus','addStep')
  el('leftBase').innerHTML=`<div class="baseLine">${icon('home')}<div><small>迎宾原点</small><b>${esc(point(doc.home)?.name || '待标注')}</b></div>${tools('settings','设置迎宾原点','sliders')}</div>`
}

function filterPoints(search) {
  el('list').innerHTML=doc.points.filter(item=>item.name.includes(search)).map(item=>
    `<div class="libraryRow ${item.id===selected?'chosen':''}" data-point="${item.id}">
      <button data-action="choose" class="stationText">${icon(item.id===doc.home?'home':item.id===doc.dock?'bolt':'pin')}
      <span><strong>${esc(item.name)}</strong><small>${source[item.source]} · ${item.id===doc.home?'原点':item.id===doc.dock?'充电等待':route().stops.some(stop=>stop.point===item.id)?'已加入':'可添加'}</small></span></button>
      ${tools('add','加入路线','plus')}</div>`).join('') || '<p class="empty">未找到匹配点位</p>'
}

function inspector() {
  const target = point(selected)
  if (!target) {
    el('inspector').innerHTML=`<section><h3>标注迎宾原点</h3><p>这张底图还没有导航点。在图内按下并拖出朝向，第一个点将作为迎宾原点。保存前请核对坐标与方向。</p>${buttons('pin','标注第一个点','pin','btn solid wide')}</section>`
    return
  }
  const item = current()
  const coordinates=`<div class="coords"><span>X <b>${target.x.toFixed(2)}</b> m</span><span>Y <b>${target.y.toFixed(2)}</b> m</span><span>朝向 <b>${target.yaw.toFixed(0)}°</b></span></div>`
  const heading=`<div class="title"><b>${item?'站点设置':'点位详情'}</b>${item?tools('remove','移出路线','trash'):''}</div>
    <section><div class="pointHead"><span class="number">${item?two(step+1):icon('pin')}</span>
    <div><h3>${esc(target.name)}</h3><small>${source[target.source]}${target.source==='map'?' · ID '+target.id.slice(2):' · 本地保存'}</small></div>
    ${tools('editPoint','编辑点位','edit')}</div>${coordinates}
    ${item?'':buttons('addSelected','加入当前路线','plus','btn solid wide')}</section>`
  if (!item) {
    el('inspector').innerHTML=heading+`<section><p>加入路线后，可为这次停靠单独设置播报和继续条件。</p>${target.source==='map'?'':buttons('deletePoint','删除本地点位','trash','btn danger')}</section>`
    return
  }
  const data=cue()
  const arrive=tab==='arrival'
  const faces=[['','不设置'],['微笑','微笑'],['专注','专注'],['眨眼','眨眼']]
  const gestures=[['','无动作'],['招手','招手'],['指引','指引'],['挥手','挥手']]
  el('inspector').innerHTML=heading+`<section class="settings">
    <div class="tabs"><button class="${arrive?'active':''}" data-action="arrival">到达后</button>
    <button class="${!arrive?'active':''}" data-action="travel">行走途中</button></div>
    <div class="heading"><b>语音播报</b>${buttons('listen','试听','voice','link')}</div>
    <div class="script"><textarea id="speech" maxlength="500" placeholder="输入播报内容…" aria-label="播报内容">${esc(data.text)}</textarea><small id="count">${data.text.length} / 500</small></div>
    <details ${data.media?'open':''}><summary>离线音频</summary><input id="media" aria-label="离线音频" placeholder="已预置的文件名，如 welcome.pcm" value="${esc(data.media)}"></details>
    <div class="two"><label>表情<select id="face">${options(faces,data.face)}</select></label>
    <label>动作<select id="gesture" ${arrive?'':'disabled'}>${arrive?options(gestures,data.gesture):'<option>行进中禁用</option>'}</select></label></div>
    </section><section>
    <div class="heading"><b>继续条件</b><small id="rule"></small></div>
    <label class="line">到站停留<span class="unit"><input type="number" id="wait" min="0" max="3600" value="${item.wait}">秒</span></label>
    <label class="line">等播报结束<input class="switch" type="checkbox" id="afterSpeech" ${checked(item.afterSpeech)}></label>
    <label class="line">等待人工确认<input class="switch" type="checkbox" id="manual" ${checked(item.manual)}></label>
    </section>`
  rule()
}
function rule() {
  const item=current()
  if (item) el('rule').textContent=item.manual?'人工继续':item.wait || item.afterSpeech?'自动继续':'立即继续'
}

function add(id) {
  if (route().stops.length>=64) throw new Error('一条路线最多 64 站。')
  route().stops.push(newStop(id))
  library=false
  mark()
  choose(id,route().stops.length-1)
  el('list').scrollTop=el('list').scrollHeight
}

function reorder(from,to) {
  const stops=route().stops
  if (to<0 || to>=stops.length || from===to) return
  stops.splice(to,0,stops.splice(from,1)[0])
  mark()
  choose(stops[to].point,to)
}

function remove() {
  route().stops.splice(step,1)
  const next=Math.min(step,route().stops.length-1)
  mark()
  choose(route().stops[next]?.point || doc.home,next)
}

function pointForm(target,addNew=false) {
  if (addNew && doc.points.length>=256) return toast('地图点位数已达到 256 个。',true)
  const remote=target.source==='map'
  const measured=target.source==='record' && status.field
  const coords=['x','y','yaw'].map((axis,index)=>`<label>${['X (m)','Y (m)','朝向 (°)'][index]}<input name="${axis}" type="number" required step="any" ${remote||measured?'readonly':''} value="${target[axis]}"></label>`).join('')
  dialog('point',addNew?'保存新点位':'点位设置',`<form id="pointForm">
    <p>${source[target.source]} · ${esc(doc.map.name)}</p>
    <label>点位名称<input name="name" value="${esc(target.name)}" maxlength="48" required ${remote?'readonly':''}></label>
    <div class="three">${coords}</div>
    ${measured&&addNew&&measured.can_pin_pose?'<p>只记录地图定位。请现场确认机器人已停稳，核对底图和朝向后保存。</p>':''}
    ${remote?'<p>原图点位只读，位置和朝向由遥控器管理。</p>':''}
    <label class="line">设为迎宾原点<input type="checkbox" class="switch" name="home" ${checked(!doc.home || target.id===doc.home)}></label>
    ${addNew?'<label class="line">同时加入当前路线<input type="checkbox" class="switch" name="append" checked></label>':''}
    <div class="dialogActions">${!remote&&!addNew?buttons('deletePoint','删除点位','trash','btn danger'):''}<button class="solid btn" type="submit">保存点位</button></div></form>`)
  const form=el('pointForm')
  if (!remote) form.elements.name.select()
  form.onsubmit=async event=>{
    event.preventDefault()
    const fields=new FormData(form)
    const updated={...target,name:fields.get('name').trim(),x:+fields.get('x'),y:+fields.get('y'),yaw:+fields.get('yaw')}
    if (measured&&addNew) {
      let live
      try { live=await api('status') } catch { return formError('连接中断，请重新录制。') }
      if (!modal.open||el('pointForm')!==form) return
      refreshStatus(live)
      const current=live.field, pose=live.position
      if (!connected||!pose||live.mapKey!==mapKey||current?.scope!==measured.scope||
          current?.generation!==measured.generation||!(current.can_record||current.can_pin_pose)||
          Math.hypot(pose.x-target.x,pose.y-target.y)>.05||Math.abs((pose.yaw-target.yaw+540)%360-180)>3)
        return formError('录点条件已变化，请关闭并重新录制。')
    }
    const map=doc.map
    const left=map.origin_x+updated.x*map.resolution,top=map.origin_y-updated.y*map.resolution
    if (!updated.name || left<0 || top<0 || left>=map.width || top>=map.height || Math.abs(updated.yaw)>180)
      return formError('请填写名称、图内坐标和 -180 至 180 度的朝向。')
    if (fields.has('append')&&route().stops.length>=64) return formError('路线已满，请取消同时加入。')
    if (!doc.home && !fields.has('home')) return formError('请先设为迎宾原点。')
    if (fields.has('home')) {
      if (doc.dock===target.id) return formError('充电等待点不能同时作为迎宾原点。')
      if (!checkRoles(target.id,doc.dock)) return formError('请先在标准点位中解除冲突的绑定。')
      doc.home=target.id
    } else if (doc.home===target.id) return formError('请先在其他点位上设置新的迎宾原点。')
    if (addNew) doc.points.push(updated)
    else Object.assign(target,updated)
    modal.close()
    mark()
    if (fields.has('append')) add(updated.id)
    else choose(updated.id,addNew?-1:step)
    toast('点位已加入草稿，请保存草稿以便下次使用。')
  }
}

function place(action,position) {
  if (action==='relocate') return runExclusive(()=>desk.place(position))
  if (action==='move') return execute('pose',position).catch(error=>toast(error.message,true))
  pointForm({...position,id:'l:'+crypto.randomUUID(),source:action==='record'?'record':'pin',name:'新点位 '+(doc.points.length+1)},true)
}

function formError(message) {
  let notice=el('formError')
  if (!notice) {
    notice=document.createElement('p')
    notice.id='formError'
    el('contents').append(notice)
  }
  notice.textContent=message
  notice.scrollIntoView({block:'nearest'})
}

function energy() {
  const policy=doc.energy
  dialog('energy','能源管理',`<div id="powerPanel"></div><form id="policy">
    <div class="two"><label>普通预警（%）<input type="number" min="21" max="99" name="warn" required value="${policy.warn}"></label>
    <label>严重低电（%）<input type="number" min="20" max="98" name="critical" required value="${policy.critical}"></label></div>
    <p>预警后完成当前引导再回充。严重低电时暂停并请求接管。以上为模拟阈值。</p>
    <label class="line">启用夜间回充<input class="switch" type="checkbox" name="night" ${checked(policy.night)}></label>
    <label class="line">每日触发时间<input type="time" name="clock" value="${policy.clock}" required></label>
    <label class="line">充满后返回迎宾原点<input class="switch" type="checkbox" name="autoReturn" ${checked(policy.autoReturn)}></label>
    <label>充电等待点<select name="dock">${options([['','未配置'],...doc.points.filter(item=>item.id!==doc.home).map(item=>[item.id,item.name])],doc.dock)}</select></label>
    <div class="dialogActions"><button class="btn" type="submit" value="charge" ${unlocked()?'':'disabled'}>模拟回充</button><button class="btn solid" type="submit">应用到草稿</button></div></form>`)
  powerPanel()
  el('policy').onsubmit=event=>{
    event.preventDefault()
    const form=new FormData(event.target)
    const warn=+form.get('warn'),critical=+form.get('critical')
    if (critical>=warn) return formError('严重低电阈值必须低于普通预警。')
    if (!checkRoles(doc.home,form.get('dock'))) return formError('请先在标准点位中解除冲突的绑定。')
    doc.energy={warn,critical,clock:form.get('clock'),night:form.has('night'),autoReturn:form.has('autoReturn')}
    doc.dock=form.get('dock')
    modal.close()
    mark()
    render()
    if (event.submitter?.value==='charge') {
      runExclusive(async()=>{ await publish(); await execute('charge') })
    } else toast('能源策略已修改，发布后生效。')
  }
}

function powerPanel() {
  if (el('powerPanel')&&!status.field) el('powerPanel').innerHTML=`<div class="batteries">${status.batteries.map((value,index)=>`<div>${icon('battery')}模拟电池 ${index+1}<b>${value}%</b><progress max="100" value="${value}"></progress></div>`).join('')}</div><p>${esc(status.fault || status.charge || phases[status.phase])}</p>`
}

function checkRoles(home,dock) {
  return Object.entries(doc.poi?.bindings||{}).every(([name,id])=>
    name==='welcome_origin'?id===home:name==='charging_station'?id===dock:id!==home&&id!==dock)
}

async function standardPoints() {
  if (!doc.home) throw new Error('请先标注迎宾原点。')
  const {pois,version:edition}=await api('poi-catalog')
  const workflows={checkin_fsm:'入住引导',elevator_escort:'乘梯引导',auto_recharge:'回充'}
  const rows=pois.map(({poi_id:key,name_zh:name,floor,next_workflow:flow})=>{
    const available=doc.points.filter(item=>key==='welcome_origin'?item.id===doc.home:
      key==='charging_station'?item.id===doc.dock:![doc.home,doc.dock].includes(item.id))
    const choices=available.map(item=>[item.id,`${item.name} · ${source[item.source]} · ${item.id}`])
    const hint=key==='charging_station'&&!doc.dock?'先设置充电等待点':'未绑定'
    return `<label class="poiRow"><span>${esc(name)} <small>${esc(key)}</small></span>
      <span class="poiFloor">${esc(floor)}${flow?' · '+esc(workflows[flow]):''}</span>
      <select name="${esc(key)}" aria-label="${esc(name)}">${options([['',hint],...choices],doc.poi?.bindings[key])}</select>
      <small class="poiPose"></small></label>`
  })
  dialog('poi','标准点位',`<form id="poiForm">
    <div class="poiSummary"><div><b>${esc(doc.map.name)}</b><small>注册表 v${esc(edition)} · 本机保存</small></div>
    <strong id="poiCount"></strong></div>
    <p>按实际位置逐一绑定。原点与充电等待点请先在地图设置中指定。保存时会一并保存当前草稿。</p>
    ${rows.join('')}<div class="dialogActions">${buttons('settings','地图设置','sliders')}
    <button class="btn solid" type="submit">保存绑定与草稿</button></div></form>`)
  const form=el('poiForm')
  const bindings=()=>Object.fromEntries([...new FormData(form)].filter(([,id])=>id))
  form.onchange=()=>{
    const used=new Set(Object.values(bindings()))
    el('poiCount').textContent=`已绑定 ${used.size} / ${pois.length}`
    for (const select of form.querySelectorAll('select')) {
      for (const entry of select.options) entry.disabled=entry.value!==select.value&&used.has(entry.value)
      const item=point(select.value)
      select.closest('label').classList.toggle('bound',!!item)
      select.nextElementSibling.textContent=item?`X ${item.x.toFixed(2)} m · Y ${item.y.toFixed(2)} m · ${item.yaw.toFixed(1)}°`:''
    }
  }
  form.onchange()
  form.onsubmit=event=>{
    event.preventDefault()
    runExclusive(async()=>{
      doc.poi={map_key:mapKey,bindings:bindings()}
      mark()
      await save()
      modal.close()
    })
  }
}

function routeManager() {
  dialog('routes','路线管理',doc.routes.map(item=>`<div class="choice"><button data-action="switchRoute" data-id="${item.id}">${icon(item.id===routeId?'checked':'route')} ${esc(item.name)}<small>${item.stops.length} 站</small></button>
    ${tools('renameRoute','重命名','edit',`data-id="${item.id}"`)}${tools('copyRoute','复制路线','copy',`data-id="${item.id}"`)}${doc.routes.length>1?tools('deleteRoute','删除路线','trash',`data-id="${item.id}"`):''}</div>`).join('')+buttons('newRoute','新建路线','plus','btn solid wide'))
}

function routeForm(action,id) {
  if (action!=='renameRoute' && doc.routes.length>=32) throw new Error('每张地图最多 32 条路线。')
  const original=doc.routes.find(item=>item.id===id)
  const rename=action==='renameRoute'
  dialog('routeForm',rename?'重命名路线':'新建路线',`<form id="routeForm"><label>路线名称<input id="newName" maxlength="48" required value="${esc(rename?original.name:original?original.name+' 副本':'未命名路线')}"></label><button type="submit" class="solid btn wide">确认</button></form>`)
  el('newName').select()
  el('routeForm').onsubmit=event=>{
    event.preventDefault()
    const name=el('newName').value.trim()
    if (!name) return formError('请填写路线名称。')
    const next=rename?original:{id:crypto.randomUUID(),stops:original?structuredClone(original.stops):[]}
    next.name=name
    if (!rename) doc.routes.push(next)
    modal.close()
    mark()
    selectRoute(next.id)
  }
}

function simulation() {
  const cases=[['move','移动模拟机器人'],['warning','普通低电预警'],['critical','严重低电'],['night','夜间触发'],['charge','模拟回充'],['charge_fail','回充失败'],['lost','定位丢失'],['estop','模拟急停'],['wrong','错票回执'],['alarm','硬件告警']]
  dialog('simulation','模拟调试',`<div id="powerPanel"></div><p id="telemetry"></p><p>所有位置、电池和告警均为模拟数据。测试前请先发布配置。</p><div class="gridButtons">${cases.map(([action,label])=>buttons(action,label)).join('')}</div>
    <label class="line">使用本机中文语音朗读<input id="narrate" type="checkbox" class="switch" ${checked(narrate)}></label>
    <small>仅本页生效，模拟等待时长按字数估算。</small>
    ${buttons('review','人工复核并模拟归位','shield','btn wide outline')}
    <p>现场模式未连接。需核验地图、定位、电池、急停和动作资源后才能在独立机端使用。</p>`)
  el('narrate').onchange=event=>{
    narrate=event.target.checked
    if (!narrate) voiceEngine?.cancel()
    else if (!localVoice()) {
      event.target.checked=narrate=false
      formError('当前浏览器未提供本机中文语音，请安装中文语音包或使用系统浏览器。')
    }
  }
  refreshStatus(status)
}

function preview() {
  const describe=data=>[data.text,data.media,data.face,data.gesture].filter(Boolean).map(esc).join(' · ')
  const list=route().stops.map((item,index)=>{
    const travel=describe(item.travel), arrival=describe(item.arrival)
    const rules=[item.afterSpeech?'播报结束':'',item.wait?'停留 '+item.wait+' 秒':'',item.manual?'人工确认':''].filter(Boolean)
    return `<div class="event"><b>${two(index+1)}　${esc(point(item.point).name)}</b>
      ${travel?`<div>途中　${travel}</div>`:''}${arrival?`<div>到达　${arrival}</div>`:''}
      <small>${rules.join(' → ')||'立即继续'}</small></div>`
  })
  const canPrepare=doc.home&&(!status.field||status.field.demo||status.field.can_record)
  dialog('preview','预览路线',`<p>${esc(route().name)} · ${list.length} 站 · 仅预览当前草稿</p>${list.join('')||'<p>请从点位库添加站点。</p>'}${canPrepare?buttons('order','准备试行单','flag','btn wide solid'):''}`)
}

function orderForm() {
  const choices=[]
  if (current()) choices.push(['single',`单站 · ${two(step+1)}　${point(current().point).name}`])
  if (route().stops.length) choices.push(['route',`整条路线 · ${route().stops.length} 站`])
  choices.push(['home','返回原点 · '+point(doc.home).name])
  const field=status.field&&!status.field.demo
  dialog('order','准备试行单',`<p>${field?'现场候选单 · 仍需机端复核':'离线演练单 · 不能用于真机'}<br>${esc(doc.map.name)} · ${esc(route().name)}</p>
    <label>试行范围<select id="scope">${options(choices,choices[0][0])}</select></label>
    <div id="trialStops"></div>
    <p>仅验证导航。保留每站停留时间，播报、表情和动作改为人工确认。试行期间关闭自动回充，低电转人工接管。</p>
    <small>文件包含地图和坐标，请仅在授权设备间传递。导出不会启动机器人。</small>
    ${buttons('issue','导出试行单','downfile','btn wide solid')}`)
  el('scope').onchange=()=>{
    const kind=el('scope').value
    const stops=kind==='single'?[current()]:kind==='home'?[newStop(doc.home)]:route().stops
    el('trialStops').innerHTML=stops.map((item,index)=>{
      const manual=item.manual||item.afterSpeech||[item.travel,item.arrival].some(data=>Object.values(data).some(Boolean))
      return `<div class="event heading"><b>${two(index+1)}　${esc(point(item.point).name)}</b><small>${item.wait} 秒 · ${manual?'人工确认':'自动继续'}</small></div>`
    }).join('')
  }
  el('scope').onchange()
}

async function issue() {
  const kind=el('scope').value
  const field=status.field&&!status.field.demo
  if (field) {
    if (dirty || !doc.map.image) throw new Error('现场试行单须先读取机端地图并保存草稿。')
    const live=await api('status')
    if (!live.field?.can_record || live.field.demo || live.mapKey!==mapKey) throw new Error('请核对现场地图及首检状态。')
  }
  const id=crypto.randomUUID()
  const trialDoc={...doc}
  delete trialDoc.poi
  const order={schema:1,id,source:field?'field':'demo',kind,route:routeId,station:kind==='single'?step:null,doc:trialDoc}
  download(JSON.stringify(order),`南湖-${field?'现场候选':'离线演练'}-${id.slice(0,8)}.json`)
  modal.close()
  toast('已导出试行单 · 未发送任务')
}

function log() {
  dialog('log','运行记录',`<p>本机模拟 · 最近 40 条记录</p><div id="events"></div>`)
  showEvents()
}

function showEvents() {
  if (el('events')) el('events').innerHTML=status.events.map(item=>`<div class="event ${item.kind}"><small>${esc(item.at)}　${item.ticket?'票号 '+esc(item.ticket):''}</small><div>${esc(item.text)}</div></div>`).join('') || '<p>还没有运行记录。发布或试跑一条路线后在这里查看。</p>'
}

async function save() {
  if (!doc.home) throw new Error('请在图内标注第一个点并设为迎宾原点。')
  const savedEdit=editSeq
  const result=await api('draft',{doc,version},'PUT')
  version=result.version
  if (savedEdit!==editSeq) throw new Error('保存期间发生编辑，请再次保存。')
  mapKey=result.selected
  mode='saved'
  mark(false)
  toast('已保存到本机 · 版本 '+version)
}

async function execute(action,value=null) {
  const seq=++requestSeq
  const result=await api('action',{action,value,token:status.token})
  if (seq===requestSeq) refreshStatus(result)
}

async function publish() {
  if (!unlocked()) throw new Error('请先结束当前模拟任务。')
  if (dirty || !version || mode!=='saved') await save()
  await execute('publish',version)
  toast('已发布到本机模拟端，未下发移动任务。')
}

async function trial(action) {
  if (!unlocked()) throw new Error('请先结束当前模拟任务。')
  if (action==='start' && !route().stops.length) throw new Error('请先加入一个站点。')
  if (action==='once' && !selected) throw new Error('请先选择一个点位。')
  await publish()
  await execute(action==='home'?'home':'start',action==='home'?null:{route:routeId,point:action==='once'?selected:null,station:action==='once'?step:-1})
  el('toast').hidden=true
}

function refreshStatus(data) {
  const changed=status?.token!==data.token
  const prior=status
  status=data
  if (!doc) return
  const {phase,target,charge,fault,position,index,total,batteries}=data
  const same=data.mapKey===mapKey
  if (data.field) {
    reflect(data,same,connected)
    if (data.map_management) desk.refresh(data,connected)
    return
  }
  const idle=phase==='idle'
  const paused=['paused','waiting'].includes(phase)
  const hold=phase==='hold'
  if (narrate && changed) {
    if (idle||hold||charge) voiceEngine.cancel()
    else if (phase==='paused') voiceEngine.pause()
    else if (prior?.phase==='paused') voiceEngine.resume()
    else if (data.cue?.text && data.cue.id!==prior?.cue?.id) {
      try {speak(data.cue.text)} catch(error) {toast(error.message,true)}
    }
  }
  locate(same&&connected&&!hold?position:null)
  el('battery').innerHTML=icon('battery')+Math.min(...batteries)+'%'
  el('battery').classList.toggle('warn',data.pending||hold)
  el('safety').innerHTML=icon('shield')+(!connected?'状态未知':fault==='急停触发'?'急停触发':hold?'需复核':'急停正常')
  el('safety').classList.toggle('warn',!connected||hold)
  el('phase').textContent=connected?(charge||phases[phase]):'模拟端已断开'
  el('signal').className=hold||!connected?'danger':''
  el('statusText').textContent=!connected?'请等待重新连接':fault || (target?`${index+1} / ${total}　${target.name}${phase==='arrival'?' · '+data.remaining+' 秒':''}${data.next?' → '+data.next:''}`:charge?'独立充电流程':`${route().stops.length} 个站点 · ${doc.points.length} 个地图点位`)
  el('statusText').title=el('statusText').textContent
  const play=el('play')
  play.innerHTML=icon(hold?'shield':idle||paused?'play':'pause')+(hold?'模拟复核':idle?'开始模拟':paused?'继续':'暂停')
  play.disabled=!connected||phase==='charging'||(idle&&!route().stops.length)
  for (const action of ['once','home','publish']) document.querySelector(`[data-action="${action}"]`).disabled=!idle||!connected
  document.querySelector('[data-action="cancel"]').disabled=!connected||idle||hold
  const cueText=data.cue?[data.cue.text||data.cue.media,data.cue.face,data.cue.gesture].filter(Boolean).join(' · '):''
  const message=!connected?'连接中断 · 任务状态待核实':fault || (data.pending?'低电或夜间回充待执行':!same?'地图与模拟端不同，需重新发布':phase==='waiting'?'等待人工确认，请点击继续':charge || cueText)
  el('message').hidden=!message
  el('message').textContent=message
  el('message').classList.toggle('warning',hold||data.pending||!connected)
  if (changed) showEvents()
  if (el('telemetry')) el('telemetry').textContent=!connected?'连接断开 · 状态未知':hold?'告警待复核 · 禁止派单':`模拟进程在线 · ${same?'同图定位有效':'待发布当前地图'} · ${phase==='idle'?'待命':phases[phase]}`
  powerPanel()
}

async function poll() {
  if (!busy && doc) {
    const seq=++requestSeq
    try {
      const data=await api('status')
      if (seq===requestSeq) { connected=true; refreshStatus(data) }
    } catch {
      if (seq===requestSeq) { connected=false; refreshStatus(status) }
    }
  }
  setTimeout(poll,connected?330:1800)
}

function exportDoc() {
  download(JSON.stringify(doc,null,2),'南湖导航-'+doc.map.id+'.json')
}

function download(content,filename) {
  const link=document.createElement('a')
  const file=new Blob([content],{type:'application/json'})
  if (file.size>8388608) throw new Error('配置超过 8 MiB，请精简后再导出。')
  link.href=URL.createObjectURL(file)
  link.download=filename
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),1000)
}

function canSwitch() {
  if (status.phase!=='idle') throw new Error('正在执行任务，请结束后切换地图。')
  return !dirty || confirm('当前草稿尚未保存，确定放弃并切换吗？')
}

async function importFile(file) {
  if (!file || !canSwitch()) return
  if (file.size>8388608) throw new Error('请导入不超过 8 MB 的 JSON 文件。')
  const response=await fetch('/api/import',{method:'POST',headers:{'Content-Type':'application/json'},body:file})
  const result=await response.json()
  if (!response.ok) throw new Error(result.detail||'文件无法解析。')
  await applyImport(result)
}

async function applyImport(result) {
  const latest=await api('workspace')
  const existing=latest.maps.find(item=>item.key===result.key)
  if (latest.version!==result.version) throw new Error('读取时存档已更新，请重新导入。')
  if (!result.reused && existing && !confirm('同一张地图已有存档。确定以导入内容作为新草稿吗？下次保存将更新原存档。')) return
  version=result.version
  mode=result.reused?'saved':'import'
  await openDoc(result.doc,result.key)
  mark(!result.reused)
  const changed=latest.maps.some(item=>item.id===doc.map.id && item.key!==result.key)
  toast(result.reused?'已载入同图的本地点位与路线。':changed?'地图版本变化，已隔离旧存档。请复核比例和点位。':'导入成功，请核对迎宾原点与地图比例。')
}

async function act(btn) {
  const action=btn.dataset.action, id=btn.dataset.id
  const idx=Number(btn.closest('[data-step]')?.dataset.step)
  const markId=btn.closest('[data-point]')?.dataset.point
  const needsModal=btn.closest('dialog')
  if (status.map_management && action.startsWith('desk-')) return desk.act(btn)
  if (status.field && ['simulation','log','energy'].includes(action)) {
    diagnostics(dialog)
    refreshStatus(status)
    return
  }
  if (needsModal && !['deletePoint','deleteRoute','charge','issue'].includes(action)) modal.close()
  switch(action) {
    case 'close': case 'editor': modal.close(); break
    case 'energy': energy(); break
    case 'poi': await standardPoints(); break
    case 'simulation': simulation(); break
    case 'log': log(); break
    case 'preview':preview();break
    case 'order':orderForm();break
    case 'issue':await issue();break
    case 'maps': {
      maps=(await api('workspace')).maps
      if (status.map_management) {
        dialog('maps','本机地图存档',buttons('desk-maps','管理机器人工作图','layers','btn wide solid')+
          '<p>下列存档仅在本机打开，不改变机器人的工作图。</p>'+
          maps.map(item=>`<div class="choice"><button data-action="switchMap" data-id="${item.key}">${icon(item.key===mapKey?'checked':'map')}${esc(item.name)}<small>ID ${esc(item.id)} · ${item.key.slice(0,6)}</small></button></div>`).join('')+
          buttons('import','导入地图或路线','upfile','btn wide'))
        break
      }
      dialog('maps','选择地图',maps.map(item=>`<div class="choice"><button data-action="switchMap" data-id="${item.key}">${icon(item.key===mapKey?'checked':'map')}${esc(item.name)} <small>ID ${esc(item.id)} · ${item.key.slice(0,6)}</small></button></div>`).join('')+buttons('readMap','读取遥控器已存地图','map','btn wide')+buttons('import','导入地图或路线','upfile','btn wide')+'<p>地图来源需接入只读适配器。本地演练可导入同图 JSON 快照。</p>')
      break
    }
    case 'readMap':
      if (canSwitch()) await applyImport(await api('read-map',{}))
      break
    case 'switchMap':
      if (canSwitch()) { await reload(id);mode='selected' }
      break
    case 'more':
      dialog('more','文件与设置',`<div class="menu">${buttons('export','导出当前地图与路线','downfile')}${buttons('import','导入配置或智元地图回执','upfile')}${buttons('settings','原点及充电等待点','sliders')}${buttons('example','重载示例草稿','map')}</div><p>支持导航控制台导出的 JSON 或包含 current、whole、topology_request 和 topology 的同图快照。仅在本机处理。</p>`)
      break
    case 'import': el('file').click(); break
    case 'export':exportDoc();break
    case 'example':
      if (canSwitch()) {
        const sample=await api('example')
        await openDoc(sample.doc,sample.key)
        mark()
      }
      break
    case 'save':await save();break
    case 'publish':await publish();break
    case 'routes':routeManager();break
    case 'switchRoute':selectRoute(id);break
    case 'renameRoute':case 'newRoute':case 'copyRoute':routeForm(action,id);break
    case 'deleteRoute':
      if (confirm('删除这条路线？点位库将保留。')) {
        doc.routes=doc.routes.filter(item=>item.id!==id)
        modal.close()
        mark()
        selectRoute(doc.routes[0].id)
      }
      break
    case 'settings':
      if (!doc.home) throw new Error('请先标注迎宾原点。')
      dialog('settings','地图设置',`<form id="baseForm"><p>${esc(doc.map.name)} · 地图 ID ${doc.map.id}</p><label>迎宾原点<select name="home">${options(doc.points.map(item=>[item.id,item.name]),doc.home)}</select></label><label>充电等待点<select name="dock">${options([['','未配置'],...doc.points.map(item=>[item.id,item.name])],doc.dock)}</select></label><button class="btn solid wide" type="submit">确认设置</button></form>`)
      el('baseForm').onsubmit=event=>{
        event.preventDefault()
        const form=new FormData(event.target)
        if (form.get('home')===form.get('dock')) return formError('两个点位不可相同。')
        if (!checkRoles(form.get('home'),form.get('dock'))) return formError('请先在标准点位中解除冲突的绑定。')
        doc.home=form.get('home')
        doc.dock=form.get('dock')
        modal.close()
        mark()
        render()
      }
      break
    case 'library': case 'steps': library=action==='library'; renderList(); break
    case 'select': choose(route().stops[idx].point,idx); break
    case 'choose': choose(markId); break
    case 'add': add(markId); break
    case 'addSelected':add(selected);break
    case 'editPoint':pointForm(point(selected));break
    case 'deletePoint':
      if (Object.values(doc.poi?.bindings||{}).includes(selected))
        return (modal.open?formError:toast)('请先在标准点位中解除绑定。')
      if (selected===doc.home||selected===doc.dock||doc.routes.some(path=>path.stops.some(stop=>stop.point===selected)))
        return (modal.open?formError:toast)('点位仍被路线或地图设置使用，请先解除绑定。')
      if (confirm('删除本地点位？')) {
        doc.points=doc.points.filter(item=>item.id!==selected)
        modal.close()
        mark()
        choose(doc.home)
      }
      break
    case 'stepMenu':
      choose(route().stops[idx].point,idx)
      dialog('menu',point(selected).name,`<div class="menu">${buttons('once','单点试跑','play')}${buttons('up','上移','up','',step===0?'disabled':'')}${buttons('down','下移','down','',step===route().stops.length-1?'disabled':'')}${buttons('remove','移出路线','trash','danger')}</div>`)
      break
    case 'up':case 'down':reorder(step,step+(action==='up'?-1:1));break
    case 'remove':remove();break
    case 'arrival':case 'travel':tab=action;inspector();break
    case 'listen':
      if (!cue().text) throw new Error('请先填写播报文字。')
      speak(cue().text)
      break
    case 'plus':case 'minus':case 'fit':magnify(action);break
    case 'expand':document.body.classList.toggle('expanded');break
    case 'browse':case 'pin':case 'move':
      if (action==='move'&&(!unlocked()||status.mapKey!==mapKey)) throw new Error('请先发布当前地图并确认空闲。')
      setTool(action)
      if (action==='pin' && innerWidth<940) el('stage').scrollIntoView()
      break
    case 'record':
      refreshStatus(await api('status'))
      if (status.field&&(!(status.field.can_record||status.field.can_pin_pose)||!status.position||status.mapKey!==mapKey)) throw new Error('机端条件变化，请先查看首检状态。')
      if (!unlocked()||status.mapKey!==mapKey) throw new Error('请先发布当前地图并在模拟待命状态录点。')
      place('record',status.position)
      break
    case 'play':
      if (status.phase==='idle') await trial('start')
      else if (status.phase==='hold') await execute('review')
      else await execute(['waiting','paused'].includes(status.phase)?'resume':'pause')
      break
    case 'once':case 'home':await trial(action);break
    case 'charge':
      modal.close()
      await publish()
      await execute(action)
      break
    default:
      if (['warning','night'].includes(action) && unlocked() && (!status.published||dirty)) await publish()
      await execute(action)
  }
}

async function runExclusive(operation) {
  if (busy||!doc) return
  busy=true
  try { await operation() }
  catch (error) { modal.open?formError(error.message):toast(error.message,true) }
  finally { busy=false }
}
document.addEventListener('click',event=>{
  const btn=event.target.closest('[data-action]')
  if (btn) runExclusive(()=>act(btn))
})
el('file').onchange=async event=>{
  await runExclusive(()=>importFile(event.target.files[0]))
  event.target.value=''
}
el('listTitle').oninput=event=>filterPoints(event.target.value)
el('inspector').oninput=event=>{
  const input=event.target
  if (['face','gesture','media','speech'].includes(input.id)) {
    cue()[input.id==='speech'?'text':input.id]=input.value
    el('count').textContent=cue().text.length+' / 500'
  } else if (input.id==='wait') current().wait=Number(input.value)
  else if (input.type==='checkbox') current()[input.id]=input.checked
  else return
  mark()
  if (!library) renderList()
  rule()
}
el('list').ondragstart=event=>{
  const row=event.target.closest('[data-step]')
  if (!row) return
  dragging=+row.dataset.step
  event.dataTransfer.setData('text/plain',row.dataset.step)
}
el('list').ondragover=event=>{
  const row=event.target.closest('[data-step]')
  if (dragging==null||!row) return
  event.preventDefault()
  document.querySelectorAll('.drop').forEach(item=>item.classList.remove('drop'))
  row.classList.add('drop')
}
el('list').ondrop=event=>{
  event.preventDefault()
  const row=event.target.closest('[data-step]')
  if (dragging!=null&&row) reorder(dragging,+row.dataset.step)
  dragging=null
}
el('list').ondragend=()=>{
  dragging=null
  document.querySelectorAll('.drop').forEach(item=>item.classList.remove('drop'))
}
window.addEventListener('beforeunload',event=>{if (dirty) {event.preventDefault();event.returnValue=''}})
window.addEventListener('keydown',event=>{
  if ((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='s') {
    event.preventDefault()
    document.querySelector('[data-action="save"]').click()
  }
})
decorate()
bindMap(place)
reload().then(poll).catch(error=>{el('phase').textContent='加载失败';toast(error.message,true)})
