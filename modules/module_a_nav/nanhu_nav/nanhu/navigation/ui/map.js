import {icon} from './icons.js'

const get = id => document.getElementById(id)
const view = get('viewport')
const world = get('world')
const robot = get('robot')
let layout, zoom = 1, base = 1, left = 0, top = 0, origin, tool = 'browse'

function pixel(point) {
  return [layout.origin_x + point.x * layout.resolution, layout.origin_y - point.y * layout.resolution]
}

function percent(point) {
  const [east,north] = pixel(point)
  return `left:${east/layout.width*100}%;top:${north/layout.height*100}%`
}

function transform() {
  if (!layout || !view.clientWidth) return
  base = Math.min((view.clientWidth - 20) / layout.width, (view.clientHeight - 112) / layout.height)
  const width = layout.width * base * zoom
  const height = layout.height * base * zoom
  left = Math.max(-width * .65,Math.min(width * .65,left))
  top = Math.max(-height * .65,Math.min(height * .65,top))
  world.style.width = width + 'px'
  world.style.height = height + 'px'
  world.style.left = (view.clientWidth - width)/2 + left + 'px'
  world.style.top = (view.clientHeight - height)/2 + top - 4 + 'px'
  get('scale').textContent = Math.round(zoom*100)+'%'
  view.classList.toggle('tiny',width < 430)
}

export async function background(doc) {
  if (doc.map.image) {
    const raw = Uint8Array.from(atob(doc.map.image),char=>char.charCodeAt(0))
    const bitmap = await createImageBitmap(new Blob([raw],{type:'image/png'}))
    const canvas = get('raster')
    canvas.width = bitmap.width
    canvas.height = bitmap.height
    canvas.getContext('2d').drawImage(bitmap,0,0)
    bitmap.close()
  }
  layout = doc.map
  get('raster').hidden = !layout.image
  get('lobby').hidden = Boolean(layout.image)
  get('mapSource').textContent = (layout.image?'已导入底图':'示例底图')+' · 虚线仅表示站序'
  setTool('browse')
  magnify('fit')
}

export function magnify(direction, event) {
  const old = zoom
  zoom = Math.min(5,Math.max(.6,zoom * (direction === 'plus'?1.2:1/1.2)))
  const box = view.getBoundingClientRect()
  const deltaX = event ? event.clientX - box.left - box.width/2 : 0
  const deltaY = event ? event.clientY - box.top - box.height/2 : 0
  left = deltaX + (left-deltaX) * zoom/old
  top = deltaY + (top-deltaY) * zoom/old
  if (direction === 'fit') { zoom = 1; left = top = 0 }
  transform()
}

export function setTool(next) {
  tool = next
  view.classList.toggle('adding',tool!=='browse')
  document.querySelectorAll('.mapTools button').forEach(button => button.classList.toggle('active',button.dataset.action===tool))
  get('hint').hidden = tool === 'browse'
  get('hint').textContent = (tool==='relocate'?'重定位 · 在实际位置按下，向机器人正前方拖动':
    (tool==='move'?'调整模拟机器人':'设置导航点')+' · 在图内按下并拖动指定朝向')+'，Esc 退出'
}

export function locate(position) {
  if (!layout) return
  robot.hidden = !position
  if (position) robot.style.cssText = percent(position)+`;--angle:${90-position.yaw}deg`
}

export function draw(doc, route, selected, choose) {
  const points = doc.points
  const nodes = route.stops.map(stop=>points.find(point=>point.id===stop.point))
  get('marks').replaceChildren()
  points.forEach(point=>{
    const indices = nodes.flatMap((item,index)=>item===point?[index+1]:[])
    const active = point.id===selected
    const pin = document.createElement('button')
    pin.className = 'marker'+(indices.length?' linked':'')+(active?' selected':'')
    pin.style.cssText = percent(point)+`;--heading:${90-point.yaw}deg;z-index:${active?7:indices.length?4:2}`
    pin.dataset.point = point.id
    pin.title = point.name+' · '+(indices.length?'第 '+indices.join('、')+' 站':'未加入路线')
    pin.setAttribute('aria-label',pin.title)
    const symbol = point.id===doc.dock?'bolt':point.id===doc.home?'home':'pin'
    pin.innerHTML = `<span>${indices.length?indices.join('·'):icon(symbol)}</span><b></b>`
    pin.querySelector('b').textContent = point.name
    pin.addEventListener('click',()=>{if (tool==='browse') choose(point.id)})
    get('marks').append(pin)
  })
  const home = points.find(point=>point.id===doc.home)
  const line = get('lines')
  line.setAttribute('viewBox',`0 0 ${layout.width} ${layout.height}`)
  const vertices = home?[home,...nodes].map(pixel):[]
  const pathData = vertices.map(vertex=>vertex.join(',')).join(' ')
  line.innerHTML = `<polyline class="outline" points="${pathData}"/><polyline class="way" points="${pathData}"/>`+
    vertices.slice(1).map(([endX,endY],index)=>{
      const [startX,startY] = vertices[index]
      const angle = Math.atan2(endY-startY,endX-startX)*180/Math.PI
      return `<path transform="translate(${(startX+endX)/2} ${(startY+endY)/2}) rotate(${angle}) scale(${layout.width/1040})" d="M-8-9 11 0-8 9-4 0Z"/>`
    }).join('')
  transform()
}

export function bindMap(onPlace) {
  new ResizeObserver(transform).observe(view)
  view.addEventListener('wheel',event=>{
    event.preventDefault()
    magnify(event.deltaY<0?'plus':'minus',event)
  },{passive:false})
  view.addEventListener('pointerdown',event=>{
    if (!layout || event.button || (tool==='browse' && event.target.closest('button'))) return
    const rect = world.getBoundingClientRect()
    const east = (event.clientX - rect.left) / rect.width * layout.width
    const north = (event.clientY - rect.top) / rect.height * layout.height
    if (tool!=='browse' && (east<0 || north<0 || east>=layout.width || north>=layout.height)) return
    view.setPointerCapture(event.pointerId)
    origin = {left,top,startX:event.clientX,startY:event.clientY,yaw:0,
      x:(east-layout.origin_x)/layout.resolution,y:(layout.origin_y-north)/layout.resolution}
    if (tool!=='browse') {
      const pointer = document.createElement('div')
      pointer.id = 'pointer'
      pointer.style.cssText = percent(origin)
      pointer.innerHTML = icon('arrow')
      world.append(pointer)
    }
  })
  view.addEventListener('pointermove',event=>{
    if (!origin) return
    const dx=event.clientX-origin.startX, dy=event.clientY-origin.startY
    if (tool==='browse') {
      left=origin.left+dx
      top=origin.top+dy
      transform()
    } else if (Math.hypot(dx,dy)>4) {
      origin.yaw = Math.round(Math.atan2(-dy,dx)*180/Math.PI)
      get('pointer').style.transform = `translate(-50%,-50%) rotate(${-origin.yaw}deg)`
    }
  })
  function clear() {
    origin = null
    get('pointer')?.remove()
  }
  view.addEventListener('pointerup',event=>{
    if (origin && tool!=='browse') {
      const action = tool
      if (action==='relocate') {
        const dx=event.clientX-origin.startX, dy=event.clientY-origin.startY
        if (Math.hypot(dx,dy)<12) {
          clear()
          get('hint').textContent='未指定朝向 · 请从机器人实际位置向正前方拖动，Esc 退出'
          return
        }
        origin.yaw=Math.round(Math.atan2(-dy,dx)*180/Math.PI)
      }
      const {x,y,yaw}=origin
      setTool('browse')
      onPlace(action,{x:+x.toFixed(4),y:+y.toFixed(4),yaw})
    }
    clear()
  })
  view.addEventListener('pointercancel',clear)
  window.addEventListener('keydown',event=>{
    if (event.key==='Escape'){ clear();setTool('browse') }
  })
}
