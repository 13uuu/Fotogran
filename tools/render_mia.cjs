// Исходник векторных анимаций Мии. Для пересборки нужны только Node.js и sharp.
// Из корня проекта: node tools/render_mia.cjs
const sharp = require('sharp')
const { join } = require('node:path')
const W = 240, H = 184, FPS = 50, seconds = 4
const ink = '#2c1c47', hair = '#513183', skin = '#ffdbbf', peach = '#ffa38b'
const white = '#fffaff', purple = '#8660ef', gold = '#ffdc63'
const path = (d, fill, width=0, line=ink) =>
  `<path d="${d}" fill="${fill}" stroke="${width ? line : 'none'}" stroke-width="${width}"/>`
const line = (d, width, color) => path(d, 'none', width, color)
const oval = (x,y,rx,ry,fill,width=0) =>
  `<ellipse cx="${x}" cy="${y}" rx="${rx}" ry="${ry}" fill="${fill}" stroke="${ink}" stroke-width="${width}"/>`
const group = (x,y,r,s,svg,sy=s) =>
  `<g transform="translate(${x} ${y}) rotate(${r}) scale(${s} ${sy})">${svg}</g>`
const star = (x,y,s,color=white,angle=0) => group(x,y,angle,s,
  path('M0 -1 Q.13 -.16 1 0 Q.13 .16 0 1 Q-.13 .16 -1 0 Q-.13 -.16 0 -1',color))
const defs = [
  ['hair','#9661eb','#57338e'], ['hood','#9d78ff','#7152da'],
  ['iris','#47274d','#ad597b'], ['face','#ffedd3','#ffd0b5'],
  ['pink','#ff97c5','#f94d8c'], ['band','#c8b8ff','#797bff']
].map(([id,a,b]) => `<linearGradient id="${id}" x2="0" y2="1"><stop stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient>`).join('')

const sin = x => Math.sin(2*Math.PI*x/seconds)
function ease(t,a,b) {
  const x = Math.max(0,Math.min(1,(t-a)/(b-a)))
  return x*x*(3-2*x)
}
function between(t,a,b,c,d) { return ease(t,a,b)-ease(t,c,d) }
function keys(t, points) {
  for (let i=1;i<points.length;i++) {
    const [a,start] = points[i-1], [b,end] = points[i]
    if (t <= b) return start + (end-start)*ease(t,a,b)
  }
  return points.at(-1)[1]
}
function pop(t) {
  return keys(t,[[0,0],[.15,1.22],[.26,.94],[.36,1]])
}

function eye(side, close, gazeX, gazeY, joy, idea) {
  const x = side*21, y = 11
  const brow = side*joy + gazeY*.52 - idea*2 + close*1.7
  let out = group(x,y-17+brow,side*(3-9*joy),1,
    line('M-6 0 Q0 -4 6 0',2.45,'#683466'))
  const aperture = 1-close
  if (aperture > .42) {
    const dx = 2.1*gazeX, dy = gazeY*2
    out += group(x,y+close*3,0,1,
      oval(0,0,11.3,12.7,'#fffdf4') +
      oval(dx,dy,8.9,10.7,'url(#iris)',1.55) +
      oval(dx,dy-1,6.6,8.5,ink) +
      oval(dx+2,dy+7,3.8,1.7,'#ef9b96') +
      oval(dx-3,dy-5,3.5,3.55,'white') +
      oval(dx+4,dy+1,1.7,1.7,'white') +
      star(dx+3,dy+2,6*idea,'#fff8b6') +
      group(0,0,0,side,
        path('M-11 0 C-11 -17 9 -19 12 -5 Q15 -5 16 -8 Q16 -2 12 -2 L11 4 C10 -11 -5 -15 -11 0',ink),1),
      aperture)
  } else {
    out += group(x, y+1,0,side,
      line(`M-8 2 Q0 ${joy>.35 ? -9 : 8} 9 1 l2 -2`,3.2,ink),1)
  }
  return out
}

function expression({left,right,gazeX,gazeY,joy,idea,mouth}) {
  let out = ''
  for (const side of [-1,1]) {
    out += oval(side*32,25,9.3,4.6,'#ff9b98')
    out += line(`M${side*32-4} 26 l1.6 -3 m2 3 l1.6 -3 m2 3 l1.6 -3`,1.25,'#f37185')
    out += eye(side,side===-1?left:right,gazeX,gazeY,joy,idea)
  }
  if (mouth>.09) {
    const h = mouth*14
    out += group(0,26,0,.7+mouth*.3,
      path(`M-10 0 Q0 3 10 0 C9 ${h*1.33} -9 ${h*1.33} -10 0Z`,'#73354f',2.4) +
      path(`M-6 ${h*.56} Q1 ${h*.18} 6 ${h*.56} Q1 ${h*1.26} -6 ${h*.56}`,'#ff8192'))
  } else if (joy>.3) {
    out += line('M-6 27 Q0 34 6 27',2.35)
  } else {
    out += line('M-3 29 q3 -3 7 0',2.45)
  }
  return group(4*gazeX,1.5*gazeY,0,1,out)
}

function headset() {
  return line('M-60 8 C-68 -72 22 -83 51 -32',10,ink) +
    line('M-60 8 C-68 -72 22 -83 51 -32',5.3,'#b499ff') +
    group(-57,12,-10,1,
      oval(0,0,15,20,'url(#band)',3) + oval(0,1,11,15,'#504398',1.8) +
      star(0,1,10,'#4ef1ff') + star(0,1,6,white)) +
    line('M-54 25 Q-50 47 -22 40',5.3,ink) +
    line('M-54 25 Q-50 47 -22 40',1.7,'#beb5ff') +
    group(-21,40,-8,1,oval(0,0,6.1,4.3,'#9480ff',2.3))
}

function head(p) {
  const flick = p.flick
  const bangs = `M-55 14 C-63 -16 -53 -52 -13 -53 C24 -59 58 -39 58 -1
    Q55 12 48 17 Q47 1 39 -10 Q13 -7 -8 -29 Q-6 -23 2 -17
    Q-15 -18 -23 -27 Q-26 -13 -42 -4 Q-49 14 -47 23 Q-55 18 -55 14Z`
  return group(p.x,p.y,p.angle,p.sx,
    path(`M-58 -3 C-58 -45 -36 -60 -7 -58 C24 -69 68 -43 64 5
      Q60 28 ${70+flick} 37 Q68 43 61 43 Q63 49 ${65+flick} 51
      Q46 62 28 51 L-29 54 Q-56 59 ${-67+flick} 46 Q-62 45 -61 41
      Q-70 40 ${-71+flick} 34 Q-60 24 -58 -3Z`,hair,3.2) +
    line(`M59 18 Q59 34 ${64+flick} 38 M-55 32 Q-54 42 ${-59+flick} 45`,3,'#8852ca') +
    oval(49,17,8,10,skin,2.4) +
    path('M-49 6 Q-48 -40 -3 -42 Q51 -45 51 9 C57 59 -48 60 -49 12Z',peach,2.7) +
    path('M-46 6 Q-39 -30 -5 -35 Q45 -29 49 9 C50 55 -45 56 -46 12Z','url(#face)') +
    expression(p) + (p.medical ? mask() : '') +
    path(bangs,'url(#hair)',2.85) +
    path('M-50 -19 Q-36 -58 -1 -48 Q21 -56 45 -29 Q22 -43 -1 -40 Q-28 -49 -50 -19','#ae7af6') +
    line('M-11 -39 Q9 -17 32 -17 M-24 -37 Q-26 -22 -39 -16',3,'#a974eb') +
    line('M-35 -32 l6 -4 M11 -42 l11 4 M28 -34 l3 2',3.3,'#e1bdff') +
    group(44,-19,16+flick,1,
      path('M0 -11 L4 -4 L12 -3 L6 3 L7 11 L0 7 L-7 11 L-6 3 L-12 -3 L-4 -4Z',gold,2.1) +
      star(-2,-2,4,white)) +
    headset() +
    path(`M-9 -52 C-20 -66 ${-10+flick} -73 ${1+flick} -70 Q-8 -66 -4 -57
      Q${7+flick} -72 ${17+flick} -63 Q6 -63 4 -55`,'#885ae1',2.6),p.sy)
}

function hoodie(p) {
  return group(p.x*.45,0,p.angle*.25,1,
    path('M-34 51 Q-58 52 -48 70 Q-45 87 0 87 Q39 87 48 73 Q53 57 34 51 Q41 36 28 35 L-30 35 Q-46 38 -34 51Z','url(#hood)',3.2) +
    path('M-31 50 Q-18 65 0 65 Q19 65 32 50 L13 41 H-17Z','#52319c',2.4) +
    line('M-14 62 v14 M14 62 v14',3.3,'#f3d9ff') +
    line('M-29 65 l-4 12 M29 66 l3 11',2.6,'#51338c') +
    line('M-43 63 l3 -4',3.4,'#c9b8ff') +
    star(0,76,6,'#cdbfff'))
}

function wave(p) {
  const {wrist,hand} = p
  return group(41,68,wrist,1,
    path('M-13 3 C-10 22 17 20 24 6 Q31 -6 30 -28 L4 -30 Q4 -9 -7 -8','url(#hood)',3.1) +
    group(17,-32,hand,1,
      path('M-11 0 Q-15 -5 -20 -13 C-25 -21 -20 -26 -15 -22 L-11 -18 L-15 -32 C-17 -40 -10 -42 -8 -35 L-5 -27 L-6 -39 C-6 -47 3 -47 3 -39 L4 -28 L6 -36 C8 -43 16 -41 14 -33 L12 -24 L14 -27 C18 -32 23 -27 20 -21 Q17 -6 11 0Z',skin,2.7) +
      line('M-11 -18 Q-3 -17 -4 -10',2,peach) +
      path('M-11 -5 Q-1 -1 13 -7 L12 1 H-10Z',peach)) +
    path('M2 -34 Q16 -38 32 -33 L32 -21 Q17 -16 2 -21Z','#ac90ff',2.8) +
    line('M10 -30 v6 M17 -31 v7 M24 -30 v6',2,'#7851ce'))
}

function chin(p) {
  return group(39,73,p.arm,1,
    path('M-13 4 C-20 -7 -16 -14 -22 -16 L4 -26 C24 -6 15 11 2 12 Q-8 12 -13 4','url(#hood)',2.9) +
    group(-11,-19,p.tap,1,
      path('M-9 2 Q-15 -4 -13 -10 L-18 -18 C-21 -23 -14 -28 -11 -22 L-6 -15 Q-3 -18 1 -15 Q7 -17 10 -10 Q13 -4 9 2Z',skin,2.75) +
      line('M-6 -15 l2 3 M1 -15 l2 3',1.8,peach)) +
    path('M-25 -17 Q-15 -23 -1 -26 L5 -15 Q-8 -8 -20 -6Z','#b294ff',2.4) +
    line('M-16 -16 l2 4 M-10 -18 l2 4 M-4 -20 l2 4',1.9,'#8062d3'))
}

function hearts(t) {
  let out = ''
  for (const [start,x,y,dir,size] of [[.33,-76,-8,-1,1],[.65,-58,-31,-1,.64],
    [1.32,67,-35,1,.76],[2.54,-69,-23,-1,1.18],[2.76,-83,-5,-1,.54]]) {
    const age=t-start
    if (age<0 || age>1) continue
    const scale=pop(age)*(1-ease(age,.65,1))
    out += group(x+dir*(10*age+4*sin(4*age)),y-29*age,dir*18,size*scale,
      path('M0 10 C-23 -4 -8 -16 0 -7 C8 -16 23 -4 0 10Z','url(#pink)',2,'#fff2fd') +
      line('M-8 -4 l2 -2',2,'#ffe6f4'))
  }
  return out
}

function thought(t) {
  const cloud = pop(t-.06)*(1-ease(t,1.83,2.03))
  const bulb = pop(t-2.04)*(1-ease(t,3.27,3.69))
  let bubbles = ''
  for (let i=0;i<3;i++) {
    const size = pop(t-.3-.21*i)
    bubbles += oval(-10+i*10,-1-1.6*sin(4*t-i*.8),3.4*size,3.4*size,['#9881ef','#7559de','#4f3598'][i])
  }
  return group(77,-44+1.6*sin(2*t),-7,cloud,
    oval(-23,22,3,3,white) + oval(-18,15,4.6,4.6,white) +
    path('M-19 10 C-30 7 -27 -9 -16 -10 C-15 -19 0 -23 6 -14 C15 -18 23 -10 22 -5 C31 5 19 14 12 12 C6 18 -8 18 -11 12 Q-15 13 -19 10Z',white,1.8,'#b4a1f7') +
    bubbles) +
    group(77,-43+2*sin(3*t),12+5*sin(3*t),bulb,
      line('M0 -21 v-6 M-15 -16 l-4 -5 M15 -16 l4 -5 M-21 -2 h-6 M21 -2 h6',3.6,'#ffcb51') +
      path('M-7 12 C-7 6 -15 5 -15 -5 C-15 -25 15 -25 15 -5 C15 5 7 6 7 12Z',gold,2.7) +
      path('M-7 12 H7 V18 Q0 26 -7 18Z','#b4a5ff',2.4) +
      line('M-6 16 h12',1.8,'#564296') +
      line('M-3 10 L-6 -2 L0 2 L6 -2 L3 10',2.3,'#ff9142') +
      line('M-9 -6 Q-9 -11 -5 -12',3.2,white)) +
    star(98,-17,8*bulb,'#ffcb58',t*48)
}

function mask() {
  return line('M-44 15 L-28 31 M47 14 L30 31 M-42 31 L-25 41 M43 29 L27 41',2.4,white) +
    path('M-31 26 Q-18 25 0 20 Q17 25 32 26 L28 40 Q2 59 -27 40Z','#94e3f5',2.4) +
    line('M-27 28 Q0 20 28 28',2.8,'#e6fcff') +
    line('M-21 32 Q0 37 22 32 M-17 37 Q0 43 18 37',1.8,'#4ba9ce') +
    line('M-18 40 Q0 46 18 40',1.6,'#cff9ff')
}

// Запястье и манжета движутся вместе. Захват второй руки привязан к краю перчатки.
function gloves(t,p) {
  const grip = between(t,0,.24,.68,.96)
  const pull = keys(t,[[0,0],[.24,0],[.64,19],[.72,-2],[.82,1],[.94,0]])
  const think = between(t,.91,1.42,3.54,4)
  const leftX = -38+9*think
  const leftY = 56+13*think+1.6*sin(t*3)
  const cuff = 12+pull
  const left = group(leftX,leftY,69*think,1,
    path('M-12 0 C-25 16 -18 29 -2 29 Q13 29 13 14 L11 0Z','url(#hood)',2.9) +
    path('M-10 3 Q-15 -4 -16 -18 C-16 -23 -11 -23 -10 -19 L-9 -15 L-10 -25 C-10 -31 -4 -31 -4 -26 L-3 -18 L-3 -29 C-3 -34 4 -34 4 -29 L4 -18 L6 -26 C7 -31 13 -30 12 -24 L11 -12 L14 -16 C18 -20 23 -16 19 -11 L11 2Z','#92e5fa',2.4) +
    line('M11 -12 Q5 -10 6 -5 M0 -28 v8 M-7 -25 l1 6',1.8,'#d9fcff') +
    path(`M-12 -1 Q0 1 11 -2 L${cuff} 5 Q${cuff+1} 9 -12 9Z`,'#64c3ed',2.3) +
    line(`M-9 2 Q-1 4 ${cuff-3} 5`,2,'#e1fcff') +
    line('M-7 14 v4 M-1 14 v4',2,'#c7b5ff'))
  const tipX = (leftX+cuff+13*(1-grip))*(1-think) + (9+p.x)*think
  const tipY = (leftY+5)*(1-think) + (41+p.y+p.tap*.13)*think
  const angle = -25+think*(34+p.tap*.35)
  const rad = angle*Math.PI/180
  const x = tipX+16*Math.cos(rad)-15*Math.sin(rad)
  const y = tipY+16*Math.sin(rad)+15*Math.cos(rad)
  const sleeve = path(`M${x-11} ${y} Q15 86 37 85 C55 84 58 67 ${x+10} ${y-5}Z`,'url(#hood)',2.9)
  const right = group(x,y,angle,1,
    path('M-10 3 Q-13 0 -12 -6 L-18 -13 C-21 -18 -15 -21 -12 -17 L-6 -11 Q-3 -15 2 -12 Q6 -14 10 -9 Q14 -5 10 2Z','#92e5fa',2.6) +
    line('M-6 -11 l2 3 M2 -12 l2 3',1.8,'#459ecb') +
    line('M-15 -15 l5 5',1.7,'#e1fcff') +
    path('M-12 1 Q-2 2 11 -4 L14 5 Q5 11 -10 10Z','#64c3ed',2.3) +
    line('M-8 4 Q2 5 9 0',2,'#e1fcff'))
  const snap = pop(t-.66)*(1-ease(t,.87,1.1))
  return left + sleeve + right + star(-13,47,9*snap,gold,-10)
}

function scene(t, hello, medical) {
  const idea = hello ? 0 : between(t,2,2.18,3.28,3.66)
  const joy = hello ? 1 : idea
  const glance = between(t,.12,.34,1.17,1.42) + between(t,1.69,1.82,2.15,2.35)
  const lift = hello ? keys(t,[[0,0],[.13,3],[.35,-7],[.52,-2],[.7,-4],[1.04,-1],[1.25,-4],
    [1.54,-1],[1.88,1],[2.32,0],[2.48,3],[2.68,-6],[2.91,0],[3.1,-2],[3.55,0]])
    : keys(t,[[0,0],[.14,3],[.4,-3],[.66,0],[1.24,2],[1.5,0],[1.87,4],[2.17,-8],
      [2.4,0],[2.64,-3],[2.91,0],[3.3,-1],[3.64,2],[4,0]])
  const angle = hello ? keys(t,[[0,0],[.14,4],[.44,-10],[.8,-4],[1.15,-9],[1.44,-4],
    [1.85,3],[2.28,0],[2.63,9],[2.98,2],[3.25,4],[3.75,0]])
    : keys(t,[[0,0],[.17,-3],[.59,-11],[1.02,-8],[1.56,6],[1.91,4],[2.22,-7],
      [2.57,-1],[2.95,-5],[3.32,-2],[3.77,3],[4,0]])
  const blink = (a,hold=.04) => between(t,a,a+.075,a+.075+hold,a+.167+hold)
  const close = hello ? blink(.06)+blink(1.69)+blink(3.43) : blink(.09)+blink(1.18)+blink(1.87,.09)+blink(3.33)
  const stretch = -lift*.005
  const p = {
    x: angle*.4, y: lift+1.1*sin(2*t), angle, sx: 1-stretch, sy: 1+stretch, joy, idea,
    flick: 3*sin(6*t)+angle*.4, gazeX: hello ? .16*sin(2*t) : .93*glance+.4*between(t,1.42,1.56,1.61,1.76),
    gazeY: hello ? -.08 : -.95*glance+.26*sin(t*4),
    left: close+(hello ? blink(2.53,.28) : blink(2.73,.1)),
    right: close+(hello ? 0 : blink(2.73,.1)),
    mouth: hello ? between(t,.17,.34,1.49,1.83)*(.92+.08*sin(7*t))+between(t,2.47,2.71,2.94,3.25) : idea*.9,
    wrist: keys(t,[[0,39],[.11,47],[.38,4],[.58,18],[.82,0],[1.05,18],[1.31,1],
      [1.62,24],[2.12,41],[2.5,44],[2.75,7],[3,21],[3.19,7],[3.59,39]]),
    hand: keys(t,[[0,25],[.18,35],[.42,-20],[.65,27],[.88,-26],[1.12,27],[1.37,-24],
      [1.77,31],[2.44,25],[2.81,-18],[3.07,21],[3.29,-16],[3.78,25]]),
    arm: keys(t,[[0,0],[.13,-9],[.41,7],[.74,0],[.95,6],[1.39,-5],[1.61,2],[1.9,-6],[2.2,26],[2.54,22],[3.25,24],[3.72,-8],[4,0]]),
    tap: 4*sin(5*t)+idea*14
  }
  const effects = star(-89,13,5+2*sin(t*4),'#80e7ff',t*90) +
    star(hello ? 93 : 80,hello ? -29 : 14,5+2*sin(t*4+1),gold,t*90)
  if (medical) {
    p.medical = true
    const look = between(t,0,.16,.76,1.18)
    p.gazeY += 1.8*look
    p.gazeX -= 1.5*look
  }
  const drawing = hoodie(p) + head(p) + (medical ? gloves(t,p) : hello ? wave(p) : chin(p))
  // Отбивка стикера следует за контуром в каждой позе.
  const contour = drawing.replace(/fill="(?!none)[^"]+"/g,'fill="#fffaff"')
    .replace(/stroke="(?!none)[^"]+"/g,'stroke="#fffaff"')
    .replace(/stroke-width="([.0-9]+)"/g, (_,width) => 'stroke-width="' + (Number(width)+3.6) + '"')
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${W*3}" height="${H*3}" viewBox="0 0 ${W} ${H}" stroke-linecap="round" stroke-linejoin="round"><defs>${defs}</defs>` +
    group(111,85,0,1,contour+drawing + effects + (hello ? hearts(t) : medical && t < .92 ? '' : thought(medical ? (t-.92)*1.26 : t))) + '</svg>'
}

async function render(name) {
  const hello = name === 'welcome.webp', medical = name === 'doctor.webp'
  const frames = []
  for (let i=0; i<FPS*seconds; i++) {
    const svg = Buffer.from(scene(i/FPS,hello,medical))
    frames.push(await sharp(svg).resize(W,H).ensureAlpha().raw().toBuffer())
  }
  const raw = {width:W, height:H*frames.length, pageHeight:H, channels:4}
  await sharp(Buffer.concat(frames),{raw})
    .webp({quality:89, smartSubsample:true, loop:0, effort:4, delay:frames.map(() => 1000/FPS)})
    .toFile(join(__dirname,'..','assets',name))
}
async function main() {
  for (const name of ['welcome.webp','thinking.webp','doctor.webp']) {
    if (!process.argv[2] || process.argv[2] === name) await render(name)
  }
}
main()
