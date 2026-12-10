import * as T from './three.module.min.js'

function unpack(b64, Type) {
  if (Uint8Array.fromBase64) return new Type(Uint8Array.fromBase64(b64).buffer)
  const binary = atob(b64)
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < bytes.length; i++) bytes[i] = binary.charCodeAt(i)
  return new Type(bytes.buffer)
}
function transform(matrix, a) {
  matrix.set(a[3],a[4],a[5],a[0], a[6],a[7],a[8],a[1], a[9],a[10],a[11],a[2], 0,0,0,1)
}
export function createView(host, inset, model) {
  const renderer = new T.WebGLRenderer({antialias:true, powerPreference:'high-performance'})
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.7))
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = T.PCFSoftShadowMap
  host.append(renderer.domElement)
  const scene = new T.Scene()
  scene.background = new T.Color(0xd2e6e7)
  const ambient = new T.HemisphereLight(0xffffff, 0x879aac, 2.15)
  ambient.position.set(0,0,1)
  scene.add(ambient)
  const light = new T.DirectionalLight(0xfff5e4, 2.25)
  light.position.set(-.4,-.48,.82)
  light.castShadow = true
  Object.assign(light.shadow.camera, {left:-.55,right:.55,top:.55,bottom:-.55, near:.01,far:2})
  light.shadow.camera.updateProjectionMatrix()
  light.shadow.normalBias = .00025
  light.shadow.mapSize.set(2048,2048)
  scene.add(light)
  const meshes = model.meshes.map(m=>{
    const g = new T.BufferGeometry()
    g.setAttribute('position',new T.BufferAttribute(unpack(m.vertices,Float32Array),3))
    g.setIndex(new T.BufferAttribute(unpack(m.faces,Uint32Array),1))
    g.computeVertexNormals()
    return g
  })
  const parts = model.geoms.map(g=>{
    let geo
    if(g.mesh>=0) geo=meshes[g.mesh]
    else if(g.kind===5) {
      geo=new T.CylinderGeometry(g.size[0],g.size[0],g.size[1]*2,24)
      geo.rotateX(Math.PI/2)
    } else geo=new T.BoxGeometry(...g.size.map(x=>2*x))
    const printed = g.mesh>=0 && g.color[0]>.9
    const color = new T.Color().setRGB(...g.color,T.SRGBColorSpace)
    if (printed) color.setHex(0xf1c57b)
    if (g.name==='table') color.setHex(0xc3dbdd)
    if (g.name.startsWith('bin_')) color.setHex(0x476f9c)
    const mat = new T.MeshStandardMaterial({color,roughness:.64,metalness:printed ? .07 : .025})
    const part = new T.Mesh(geo,mat)
    part.castShadow = g.name!=='table'
    part.receiveShadow = true
    part.matrixAutoUpdate = false
    scene.add(part)
    return part
  })
  const ground = new T.Mesh(new T.PlaneGeometry(20,20),new T.MeshStandardMaterial({color:0xc6dddd,roughness:.95}))
  ground.position.z=-.032; ground.receiveShadow=true; scene.add(ground)
  const lines=[]
  for(let i=-7;i<=23;i++) {
    const x=i*.02
    if(x<.48) lines.push(x,-.258,.0002,x,.258,.0002)
  }
  for(let i=-12;i<=12;i++) lines.push(-.159,i*.02,.0002,.479,i*.02,.0002)
  const grid = new T.BufferGeometry()
  grid.setAttribute('position',new T.Float32BufferAttribute(lines,3))
  scene.add(new T.LineSegments(grid,new T.LineBasicMaterial({color:0x829f9f,transparent:true,opacity:.18})))
  // Looking along (1, -1, 1) with an orthographic lens gives equal axis scales.
  const bench = new T.OrthographicCamera(-1, 1, 1, -1, .002, 12)
  bench.up.set(0, 0, 1)
  const target = new T.Vector3(.115, 0, .09)
  bench.position.copy(target).add(new T.Vector3(.6, -.6, .6))
  bench.lookAt(target)

  const wrist = new T.PerspectiveCamera(66, 4/3, .002, 12)
  wrist.matrixAutoUpdate = false
  let width = 0, height = 0, insetRect, hasPose = false
  renderer.shadowMap.autoUpdate = false

  function draw() {
    if (!hasPose || !width || !height) return
    renderer.setScissorTest(false)
    renderer.setViewport(0, 0, width, height)
    renderer.shadowMap.needsUpdate = true
    renderer.render(scene, bench)
    if (insetRect.width && insetRect.height) {
      const {x, y, width: w, height: h} = insetRect
      renderer.setScissor(x, y, w, h)
      renderer.setViewport(x, y, w, h)
      renderer.setScissorTest(true)
      renderer.render(scene, wrist)
      renderer.setScissorTest(false)
    }
  }

  function resize() {
    const surface = host.getBoundingClientRect()
    const box = inset.getBoundingClientRect()
    width = Math.round(surface.width)
    height = Math.round(surface.height)
    if (!width || !height) return
    renderer.setSize(width, height, false)
    const aspect = width / height
    const halfHeight = Math.max(.23, .25 / aspect)
    Object.assign(bench, {
      left: -halfHeight * aspect, right: halfHeight * aspect,
      top: halfHeight, bottom: -halfHeight
    })
    bench.updateProjectionMatrix()
    insetRect = {
      x: Math.round(box.left - surface.left), y: Math.round(surface.bottom - box.bottom),
      width: Math.round(box.width), height: Math.round(box.height)
    }
    if (box.height) {
      wrist.aspect = box.width / box.height
      wrist.updateProjectionMatrix()
    }
    draw()
  }

  const observer = new ResizeObserver(resize)
  observer.observe(host)
  observer.observe(inset)
  resize()
  const cameraCanvas = document.createElement('canvas')
  cameraCanvas.width = 320
  cameraCanvas.height = 180
  const cameraContext = cameraCanvas.getContext('2d', {alpha: false})
  return (state, capture = false) => {
    hasPose = true
    state.geoms.forEach((pose, i) => {
      transform(parts[i].matrix, pose)
      parts[i].matrixWorldNeedsUpdate = true
    })
    transform(wrist.matrix, state.camera)
    wrist.matrixWorldNeedsUpdate = true
    draw()
    if (capture) {
      const source = renderer.domElement
      const scale = Math.min(320 / source.width, 180 / source.height)
      const w = Math.round(source.width * scale), h = Math.round(source.height * scale)
      cameraContext.fillRect(0, 0, 320, 180)
      cameraContext.drawImage(source, (320-w)/2, (180-h)/2, w, h)
      return cameraCanvas.toDataURL('image/jpeg', 0.72).split(',')[1]
    }
  }
}
