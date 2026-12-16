import {icon} from './icons.js'
import {setTool} from './map.js'

const get=id=>document.getElementById(id)
const labels={switch:'切换工作图',global:'全局重定位',manual:'手动重定位',check:'核对当前定位'}
const states={
  idle:'尚未操作',switching:'正在回读目标地图',switched:'工作图已切换，请重新定位',
  observing:'正在核对同图定位',observed:'定位数据一致，待现场复核',
  unknown:'结果待核实，已锁定重复操作',reviewed:'已人工结案，未计为成功'
}
const waiting=phase=>['switching','observing'].includes(phase)
const blocked=phase=>waiting(phase)||phase==='unknown'
const coords=pose=>pose?`X ${pose.x.toFixed(2)} m　Y ${pose.y.toFixed(2)} m　朝向 ${pose.yaw.toFixed(1)}°`:'暂无新鲜定位'
const callout=(label,detail)=>`<div class="mapCard"><strong>${label}</strong><small>${detail}</small></div>`

export function createDesk({api,dialog,buttons,esc,editor,download}) {
  let listing, pending, operation, rehearsal, lastCheck=0, polling=false
  const request=(name,data={})=>api('maps/'+name,data)
  const modal=get('modal')
  const current=()=>listing.maps.find(item=>item.id===listing.current)
  const open=name=>modal.open&&modal.dataset.panel===name
  const button=(name,label,symbol,kind='btn',disabled=false)=>buttons('desk-'+name,label,symbol,kind,disabled?'disabled':'')
  const title=item=>esc(item?.name||'未匹配到地图')+' · ID '+esc(item?.id||'—')

  async function showMaps(localize=false) {
    dialog('robotMaps','机器人工作图','<p>正在读取机端地图列表…</p>')
    listing=await request('list')
    if (!open('robotMaps')) return
    operation=listing.operation
    if (blocked(operation.phase)) return progress(operation)
    const {key,doc}=editor()
    const same=listing.key===key&&current()
    if (localize&&same) return localization()
    const rows=listing.maps.map(item=>{
      const active=item.id===listing.current
      return `<div class="deviceMap" data-name="${esc(item.name+' '+item.id)}">
        ${icon(active?'checked':'map')}<div><b>${esc(item.name)}</b><small>ID ${esc(item.id)}</small></div>
        ${active?'<span>当前工作图</span>':buttons('desk-switch','切换','','btn',`data-id="${esc(item.id)}" ${listing.writable&&listing.key?'':'disabled'}`)}</div>`
    }).join('')
    dialog('robotMaps','机器人工作图',`${callout(title(current()),'本机草稿 · '+esc(doc.map.name)+(same?'　同图':'　请读取当前工作图'))}
      <div class="gridButtons">${buttons('readMap','读取机端地图','downfile')}${button('locate','重定位','locate','btn solid',!same)}</div>
      <p>${listing.writable?'切换会改变机器人正在使用的地图。请先保存草稿，确认机器人停稳。':'机端仅开放读取和定位核对，切换与重定位需机端开启地图操作。'}</p>
      <label class="search">${icon('search')}<input id="mapFilter" placeholder="按名称或编号查找 · ${listing.maps.length} 张"></label>
      <div id="deviceMaps">${rows||'<p>机端没有已保存的地图。</p>'}</div>
      <div class="gridButtons">${buttons('maps','本机地图存档','layers')}${button('maps','刷新列表','history')}</div>`)
    get('mapFilter').oninput=event=>{
      const query=event.target.value.trim().toLowerCase()
      for (const row of document.querySelectorAll('.deviceMap')) row.hidden=!row.dataset.name.toLowerCase().includes(query)
    }
  }

  function localization() {
    dialog('localization','重定位',`${callout(title(current()),coords(editor().status.position))}
      <p>已用遥控器完成重定位时，先核对当前定位。核对只读取数据，不向机器人发送指令。</p>
      ${button('check','核对当前定位','checked','btn wide outline')}
      <div class="gridButtons">${button('global','全局重定位','locate','btn solid',!listing.writable)}${button('manual','在图上指定姿态','pin','btn',!listing.writable)}</div>
      <p>全局模式使用当前工作图自动匹配。手动模式在机器人实际位置按下并向正前方拖动，使用实测高度。请勿点选导航目的地。</p>
      ${button('maps','返回机器人地图','map','btn wide')}`)
  }

  async function prepare(action, target=listing.current, pose=null) {
    const {dirty,key}=editor()
    if (dirty&&action==='switch') throw new Error('请先保存或导出本机草稿，再切换机器人工作图。')
    if (action!=='switch'&&key!==listing.key) throw new Error('请重新读取机器人工作图。')
    const item=listing.maps.find(entry=>entry.id===target)
    if (!item) throw new Error('请刷新地图列表。')
    pending=await request('prepare',{action,target,identity:item.identity,key:listing.key,generation:listing.generation,pose})
    if (action==='check') return commit()
    dialog('mapConfirm','确认'+labels[action],`${callout(title(pending.target),action==='switch'?'原工作图 · ID '+esc(pending.current):'仅对当前工作图生效')}
      ${pose?`<p>${coords(pending.pose)}<br>高度 ${pending.pose.z.toFixed(3)} m · 来自当前里程计</p>`:''}
      <p>即将向真机发送${labels[action]}请求。${action==='switch'?'切换后需要重新定位。':'请现场比对机器人位置和朝向。'}确认有效期 30 秒。</p>
      <label class="attend"><input type="checkbox" id="attended">已确认机器人停稳、无导航或建图任务、遥控器无人操作，目标地图与现场一致</label>
      <div class="gridButtons">${buttons('close','取消')}${button('commit','确认发送','send','btn solid',true)}</div>`)
    get('attended').onchange=event=>{document.querySelector('[data-action="desk-commit"]').disabled=!event.target.checked}
  }

  async function commit() {
    if (!pending||pending.action!=='check'&&!get('attended')?.checked) throw new Error('请重新确认现场条件。')
    const {token}=pending
    pending=null
    operation={phase:'unknown'}
    dialog('mapProgress','操作进度','<p>正在提交，未核实前请不要重复操作。</p>')
    try {
      progress(await request('commit',{token,confirmed:true}))
    } catch(error) {
      dialog('mapProgress','请核实机端状态',`<p>${esc(error.message)}</p>${button('maps','重新读取操作状态','history','btn wide')}`)
    }
  }

  function progress(result) {
    operation=result
    const {phase,position,action,target,elapsed_ms:elapsed}=result
    let detail=''
    if (waiting(phase)) detail=`<progress max="60" value="${Math.min(60,elapsed/1000)}"></progress>
      <p>已等待 ${Math.floor(elapsed/1000)} 秒 · 最长 60 秒。关闭窗口不会撤销提交。</p>`
    if (phase==='switched') detail=`<p>请读取新图，再执行重定位。原地图草稿仍在本机。</p>${buttons('readMap','读取新工作图','map','btn solid wide')}`
    if (phase==='observed') detail=`<p>工作图回读、连续里程计与定位坐标一致。请在图中核对实物位置与朝向，数据一致不能证明定位正确。</p>${buttons('close','回到地图核对','locate','btn wide solid')}`
    if (phase==='unknown') detail=`<p>回执、地图或定位未能核实。先用遥控器确认实际工作图、定位过程已结束且本体停稳。手动模式中断请按厂商流程处理。</p>
      <label class="attend"><input id="reviewed" type="checkbox">我已在现场核实，确认结束本次操作</label>
      ${button('review','人工结案，不重发','shield','btn wide')}`
    dialog('mapProgress',labels[action]||'操作进度',`${callout(states[phase],'目标 ID '+esc(target||'—')+' · '+coords(position))}${detail}`)
  }

  async function testPoint() {
    const {dirty,version,key,selected,status}=editor()
    if (dirty||!version||!selected) throw new Error('请选中一个点位并保存当前草稿。')
    rehearsal=await api('single-rehearsal',{key,version,point:selected})
    const {result,point,distance,warn}=rehearsal
    const source={map:'遥控器原图点',pin:'本地标点',record:'定位录点'}[point.source]
    dialog('singleTest','单点验证',`${callout(esc(point.name)+' · '+source,coords(point))}
      <p>${distance===null?'定位未知':`距目标直线 ${distance.toFixed(2)} m，实际路径由机端规划`}。${point.source==='map'?'原图点朝向请与遥控器核对。':''}</p>
      <div class="event heading"><b>离线派单与到达判定</b><span>${result.passed?'通过':'未通过'} · ${result.completed} / ${result.issued} 站</span></div>
      <div id="trialChecks" data-warn="${warn}"></div>
      <p>本次使用合成回执，未验证实际可达性。真机试行需另行核对充电器断开、两米净空、落地监护和独立许可，现场终端负责启动与取消。</p>
      ${button('download','导出演练单','downfile','btn wide outline')}`)
    checks(status)
  }

  function checks(status) {
    const container=get('trialChecks')
    if (!container||!open('singleTest')) return
    const {field}=status
    const same=status.mapKey===editor().key
    const battery=field.batteries.filter(Number.isInteger)
    const warn=Number(container.dataset.warn)
    const rows=[
      ['工作图与定位',same&&!blocked(operation?.phase)&&(field.can_pin_pose||field.can_record)?'同图稳定':'待核对'],
      ['电池最低电量 > '+warn+'%',battery.length?Math.min(...battery)+'%':'未知'],
      ['急停状态',field.estop===false?'未触发':field.estop?'已触发':'未知'],
      ['运控 MOTION',field.action==='MotionControlAction_MOTION'?'已确认':'待确认'],
      ['真机运动','锁定 · 本页仅演练']
    ]
    container.innerHTML=rows.map(([key,value])=>`<div class="event heading"><b>${key}</b><span>${value}</span></div>`).join('')
  }

  async function refresh(status,connected) {
    checks(connected?status:{mapKey:'',field:{batteries:[]}})
    if (blocked(operation?.phase)) {
      document.querySelector('[data-action="record"]').disabled=true
      get('message').textContent=states[operation.phase]+' · 点击机器人地图查看'
    }
    if (!connected||polling||performance.now()<lastCheck+(waiting(operation?.phase)?1000:5000)) return
    lastCheck=performance.now()
    polling=true
    const previous=operation
    try {
      const result=await request('progress')
      if (previous!==operation) return
      operation=result
      if (open('mapProgress')&&(waiting(previous?.phase)||result.phase!==previous?.phase)) progress(result)
    } catch {
      if (open('mapProgress')&&waiting(previous?.phase)) get('contents').textContent='地图服务中断，正在重新查询。请现场复核，勿重复提交。'
    } finally { polling=false }
  }

  async function act(button) {
    const action=button.dataset.action.slice(5)
    switch(action) {
      case 'maps': return showMaps()
      case 'locate': return showMaps(true)
      case 'switch': return prepare(action,button.dataset.id)
      case 'check': case 'global': return prepare(action)
      case 'manual': modal.close();setTool('relocate');break
      case 'commit': return commit()
      case 'review':
        if (!get('reviewed').checked) throw new Error('请先在现场核对。')
        operation=await request('review',{token:operation.review_token,confirmed:true})
        return showMaps()
      case 'test': return testPoint()
      case 'download': download(JSON.stringify(rehearsal.order),'南湖-单点演练-'+rehearsal.order.id.slice(0,8)+'.json');break
    }
  }
  return {act,refresh,place:pose=>prepare('manual',listing.current,pose)}
}
