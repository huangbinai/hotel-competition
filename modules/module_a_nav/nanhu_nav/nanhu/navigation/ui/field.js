import {icon} from './icons.js'
import {locate} from './map.js'

const get=id=>document.getElementById(id)
const labels={
  'source.unavailable':'未接通匹配的 HDU 只读服务',
  'scope.map_edit':'仅编辑本地地图和路线，运动已锁定',
  'map':'地图读取失败，请核对遥控器当前工作图',
  'map.snapshot':'地图版本发生变化，请重新读取',
  'map.unavailable':'未取得新鲜工作地图编号',
  'map.unconfirmed':'待核对底图和工作地图',
  'position.unavailable':'未取得新鲜地图定位',
  'position.unstable':'等待机器人位置稳定',
  'action.unavailable':'运控状态待核实',
  'emergency.clear_state':'急停或告警字段不完整',
  'emergency.asserted':'急停或硬件告警已触发',
  'emergency.missing_or_invalid':'缺少有效急停数据',
  'bms.missing_or_invalid':'缺少有效电池数据',
  'battery.low':'电量过低，请人工核实',
  'ros.stopped':'ROS 2 订阅已停止'
}

function init(demo,manage) {
  document.body.classList.add('field')
  document.title=(demo?'只读样例':'真机只读')+' · 南湖礼宾'
  document.querySelector('.mode').innerHTML='<i></i>'+(demo?'只读样例':'真机只读')
  document.querySelector('nav [data-action="log"]').innerHTML=icon('shield')+'首检状态'
  document.querySelector('nav [data-action="energy"]').hidden=true
  document.querySelector('.test').innerHTML=icon('sliders')+'查看读数'
  const publish=document.querySelector('[data-action="publish"]')
  publish.dataset.action='readMap'
  publish.innerHTML=icon('map')+'读取机端地图'
  document.querySelector('.commands').innerHTML=`<button class="btn" data-action="export">${icon('downfile')}导出配置</button>
    <button class="btn solid" data-action="log">${icon('shield')}查看首检状态</button>`
  if (manage) {
    document.title='地图与定位 · 南湖礼宾'
    document.querySelector('.mode').innerHTML='<i></i>真机 · 运动锁定'
    document.querySelector('.commands').innerHTML=`<button class="btn" data-action="desk-maps">${icon('layers')}机器人地图</button>
      <button class="btn solid" data-action="desk-locate">${icon('locate')}重定位</button>
      <button class="btn" data-action="desk-test">${icon('flag')}单点验证</button>`
  }
}

export function diagnostics(dialog) {
  dialog('inspection','首检状态',`<div id="reportRows"></div><p id="alerts"></p>
    <p>仅显示采集结果和录点条件。请现场核对软件版本、定位与底图方向。此页面没有运动权限。</p>`)
}

export function reflect(data,same,connected) {
  const field=data.field
  if (!document.body.classList.contains('field')) init(field.demo,data.map_management)
  const available=connected&&!field.blockers.includes('source.unavailable')
  const editing=available&&Boolean(field.scope)
  const withPose=editing&&field.scope==='map-tf'
  const pose=available&&same?field.position:null
  const canRecord=Boolean(pose&&(field.can_record||field.can_pin_pose))
  const packs=available?field.batteries:[null,null]
  const battery=packs.filter(Number.isInteger)
  const charge=battery.length?Math.min(...battery)+'%':'未知'
  const emergency=!available||field.estop===null?'急停未知':field.estop?'急停触发':'急停未触发'
  const alerts=field.blockers.filter(key=>key!=='scope.map_edit').map(key=>labels[key]||'需复核 · '+key)
  if (field.missing.length) alerts.push('急停报文缺少 '+field.missing.join('、'))
  const reason=!available?labels['source.unavailable']:!field.map_key?alerts[0]||labels['map.unconfirmed']:
    !same?'请读取机端地图':alerts[0]||''
  locate(pose)
  get('robot').title=field.demo?'样例坐标':'机端上报的坐标'
  get('phase').textContent=editing?'地图编辑':canRecord?'可录制点位':available?'首检待核对':'只读端未连接'
  get('signal').className=canRecord||editing&&!reason?'':'danger'
  get('statusText').textContent=reason||(editing?withPose?'定位稳定 · 可标点':'可手动标点 · 未采集定位':'只读连接 · 运动已锁定')
  get('battery').innerHTML=icon('battery')+charge
  get('safety').textContent=emergency
  get('safety').classList.toggle('warn',!available||field.estop!==false)
  const record=document.querySelector('[data-action="record"]')
  const label=withPose?'定位标点':'录制当前位置'
  if (record.textContent!==label) record.innerHTML=icon('locate')+label
  record.disabled=!canRecord
  record.title=editing&&!withPose?'纯读图模式不采集定位':reason
  get('message').hidden=false
  const mapHint=data.map_management?'工作图 ID '+field.map_id+' · 运动已锁定':labels['scope.map_edit']
  get('message').textContent=reason||(editing?mapHint:field.demo?'联调样例 · 无真实设备':'机端只读 · 运动已锁定')
  get('message').classList.toggle('warning',Boolean(reason))
  if (get('reportRows')) {
    const age=key=>available&&Number.isInteger(field.ages[key])?' · '+field.ages[key]+' ms':''
    const rows=[
      ['数据源',!available?'已断开':editing?withPose?'HDU 地图与定位':'HDU 仅地图':field.demo?'离线联调样例':'HDU 只读通道'],
      ['工作地图',available&&field.map_id?'ID '+field.map_id+age('map'):'未知'],
      ['电池槽 1 / 2',packs.map(value=>value===null?'无读数':value+'%').join(' / ')+age('bms')],
      ['急停',emergency+age('emergency')],
      ['运控',available&&field.action?field.action.replace('MotionControlAction_','')+age('action'):'未知'],
      ['地图定位',pose?pose.x.toFixed(2)+' m, '+pose.y.toFixed(2)+' m, '+pose.yaw.toFixed(1)+'°'+age('position'):'未确认'],
      [editing?'允许定位标点':'允许录点',canRecord?'是':'否']
    ]
    get('reportRows').replaceChildren(...rows.map(([label,value])=>{
      const row=document.createElement('div')
      row.className='event heading'
      const name=document.createElement('b')
      const result=document.createElement('span')
      name.textContent=label
      result.textContent=value
      row.append(name,result)
      return row
    }))
    if (editing) alerts.push('电池、急停和运控未采集。仅可保存本地草稿，不可签发试行单。')
    get('alerts').textContent=!available?reason:alerts.join('，')||reason||'接收条件符合本轮只读录点要求。'
  }
}
