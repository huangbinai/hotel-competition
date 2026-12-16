const paths = {
  route:'M7 5h10a4 4 0 0 1 0 8H7a3 3 0 0 0 0 6h9 M7 5a2.5 2.5 0 1 0-5 0 2.5 2.5 0 1 0 5 0M16 16l5 3-5 3z',
  bolt:'M14 2 4 14h7l-1 8 10-12h-7z',
  history:'M3 4v6h6M3 10a9 9 0 1 1 1.7 8M12 7v6l3 2',
  battery:'M3 6h15q2 0 2 2v8q0 2-2 2H3q-2 0-2-2V8q0-2 2-2M23 10v4M5 10v4m4-4v4m4-4v4',
  shield:'M12 2 3 6v6q1 7 9 10 8-3 9-10V6ZM8 12l3 3 5-6',
  map:'M2 5l7-3 6 3 7-3v17l-7 3-6-3-7 3ZM9 2v17m6 3V5',
  down:'m6 9 6 6 6-6',up:'m6 15 6-6 6 6',right:'m9 6 6 6-6 6',
  more:'M5 12h.3m6.6 0h.3m6.5 0h.3',
  save:'M4 3h12l5 5v13H3V3ZM8 3v6h8V3M7 21v-7h10v7',
  send:'M22 2 2 10l9 3 3 9ZM11 13 22 2',
  pan:'M7 12V6a1.6 1.6 0 0 1 3.2 0v5-7a1.6 1.6 0 0 1 3.2 0v7-6a1.6 1.6 0 0 1 3.2 0v7-4a1.6 1.6 0 0 1 3.2 0v7a7 7 0 0 1-7 7q-3 0-5-2l-5-6a2 2 0 0 1 2.5-2z',
  pin:'M20 10q0 5-8 12Q4 15 4 10a8 8 0 1 1 16 0M9 10a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
  locate:'M4 12a8 8 0 1 0 16 0 8 8 0 1 0-16 0M12 1v5m0 12v5M1 12h5m12 0h5M10 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
  expand:'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5',
  fit:'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5M8 12a4 4 0 1 0 8 0 4 4 0 1 0-8 0',
  plus:'M12 4v16M4 12h16',minus:'M4 12h16',x:'m6 6 12 12M6 18 18 6',
  robot:'M12 3v4m-1-4h2M6 7h12q3 0 3 3v7q0 3-3 3H6q-3 0-3-3v-7q0-3 3-3ZM8 12v3m8-3v3M1 12v3m22-3v3',
  flag:'M5 22V3q4-2 8 0t8 0v11q-4 2-8 0t-8 0',
  play:'M6 3v18l15-9Z',pause:'M6 4h4v16H6zm8 0h4v16h-4z',stop:'M5 5h14v14H5z',
  home:'M2 11 12 2l10 9M5 9v12h5v-7h4v7h5V9',
  sliders:'M3 6h4m4 0h10M3 18h10m4 0h4M7 3v6h4V3ZM13 15v6h4v-6Z',
  clock:'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 6v6l4 2',
  voice:'M3 9h4l5-5v16l-5-5H3ZM16 8q4 4 0 8m3-11q7 7 0 14',
  trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',
  edit:'m16 4 4 4M4 16 17 3l4 4L8 20l-5 1Z',
  search:'M3 10a7 7 0 1 0 14 0 7 7 0 1 0-14 0M15 15l6 6',
  check:'m4 12 5 5L20 6',checked:'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0m5 0 3 3 5-6',
  layers:'m2 7 10-5 10 5-10 5Zm0 5 10 5 10-5M2 17l10 5 10-5',
  grip:'M9 5h.1M9 12h.1M9 19h.1M15 5h.1M15 12h.1M15 19h.1',
  arrow:'M3 12h18m-6-6 6 6-6 6',
  info:'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 11v5m0-9v.1',
  copy:'M8 8h13v13H8zM4 16H3V3h13v1',
  downfile:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
  upfile:'M12 15V3m-5 5 5-5 5 5M4 16v5h16v-5',
}
export function icon(name) {
  const fill = ['play','pause'].includes(name) ? 'currentColor' : 'none'
  const stroke = ['grip','more'].includes(name) ? 3.6 : 1.85
  return '<svg class="icon" aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="'+fill+'" stroke="currentColor" stroke-width="'+stroke+'" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[name]+'"/></svg>'
}
export function decorate(root=document) {
  root.querySelectorAll('[data-icon]').forEach(element => {
    element.insertAdjacentHTML('afterbegin',icon(element.dataset.icon))
    element.removeAttribute('data-icon')
  })
}
