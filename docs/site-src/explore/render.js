import * as T from 'three';
import {RoomEnvironment} from 'three/examples/jsm/environments/RoomEnvironment.js';

// A fixed light environment for interactive fittings. The scanned terrain already has daylight.
export function studio(canvas) {
  const gl=new T.WebGLRenderer({canvas,powerPreference:'high-performance',antialias:false});
  const scene=new T.Scene(),cam=new T.PerspectiveCamera(40,1,.03,1600);
  const hemi=new T.HemisphereLight(0xfff9e6,0xb7ccdd,1.1);
  const sun=new T.DirectionalLight(0xfff4d6,1.7);
  sun.position.set(-50,85,40);
  const generator=new T.PMREMGenerator(gl),lights=new RoomEnvironment();
  scene.environment=generator.fromScene(lights,.04).texture;
  scene.environmentIntensity=.48;
  generator.dispose();lights.dispose();
  scene.add(hemi,sun);
  const sky=new T.Mesh(new T.SphereGeometry(1,32,16),new T.ShaderMaterial({
    side:T.BackSide,depthWrite:false,
    uniforms:{evening:{value:0}},
    vertexShader:`varying vec3 d;void main(){d=position;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}`,
    fragmentShader:`varying vec3 d; uniform float evening;
    void main(){
      vec3 v=normalize(d);
      float h=pow(max(0.,v.y),.58);
      vec3 c=mix(vec3(.84,.91,.94),vec3(.12,.40,.72),h);
      c=mix(c,mix(vec3(1.,.53,.29),vec3(.085,.18,.38),sqrt(h)),evening);
      float s=max(0.,dot(v,normalize(vec3(-.60,.68-.54*evening,.40))));
      c+=pow(s,14.)*vec3(.38,.24,.12)+vec3(.9,.68,.38)*pow(s,900.);
      gl_FragColor=vec4(c,1.);
    }`
  }));
  scene.add(sky);
  const stage=new T.Mesh(new T.PlaneGeometry(5200,5200),new T.ShaderMaterial({
    uniforms:{halfSize:{value:new T.Vector2()},pad:{value:6}},
    vertexShader:`varying vec3 wp;void main(){wp=(modelMatrix*vec4(position,1.)).xyz;gl_Position=projectionMatrix*viewMatrix*vec4(wp,1.);}`,
    fragmentShader:`varying vec3 wp;uniform vec2 halfSize;uniform float pad;
    void main(){
      vec2 p=wp.xz-vec2(modelMatrix[3].x,modelMatrix[3].z);
      vec2 v=max(abs(p)-halfSize,0.);
      float r=length(p/halfSize),d=length(v)/pad;
      vec2 xy=(p+halfSize)/(pad*1.35);
      vec2 grid=abs(fract(xy-.5)-.5)/max(fwidth(xy),vec2(.001));
      float lines=1.-smoothstep(0.,.86,min(grid.x,grid.y));
      vec3 c=mix(vec3(.004,.011,.019),vec3(.017,.054,.067),1.-smoothstep(0.,2.45,r));
      c+=vec3(.011,.022,.024)*lines*(1.-smoothstep(1.,2.6,r));
      c*=.31+.69*smoothstep(.03,1.5,d);
      gl_FragColor=vec4(c,1.);
    }`.replace('varying vec3 wp;','uniform mat4 modelMatrix;varying vec3 wp;')
  }));
  stage.rotation.x=-Math.PI/2;
  scene.add(stage);
  // Cache sun depth for the static exterior. Moving fixtures and cutaways never cast
  // onto unrelated floors, and moving the camera does not rerender the light pass.
  const resolution=matchMedia('(pointer:coarse)').matches?1536:3072;
  let sunlight=null,lightCamera=null;
  const lightSpace=new T.Matrix4();
  const sunTarget=new T.WebGLRenderTarget(resolution,resolution,{
    depthTexture:new T.DepthTexture(resolution,resolution),generateMipmaps:false
  });
  function shadows(exterior,evening){
    if(!lightCamera){
      lightCamera=new T.OrthographicCamera(-320,320,320,-320,1,1150);
      const materialSet=new Set();
      for(const mesh of exterior){
        const m=mesh.material;
        if(materialSet.has(m))continue;
        materialSet.add(m);
        const prior=m.onBeforeCompile.bind(m),id=m.customProgramCacheKey();
        m.customProgramCacheKey=()=>id+'-field-shade';
        m.onBeforeCompile=(shader,renderer)=>{
          prior(shader,renderer);
          shader.uniforms.sunlightMap={value:sunTarget.depthTexture};
          shader.uniforms.sunMatrix={value:lightSpace};
          shader.vertexShader='varying vec4 sunlightPos; uniform mat4 sunMatrix;\n'+shader.vertexShader.replace(
            '#include <project_vertex>','#include <project_vertex>\nsunlightPos=sunMatrix*modelMatrix*vec4(transformed,1.);');
          shader.fragmentShader='varying vec4 sunlightPos; uniform sampler2D sunlightMap;\n'+shader.fragmentShader.replace(
            '#include <color_fragment>',`#include <color_fragment>
            vec3 spot=sunlightPos.xyz*.5+.5;
            vec2 stride=1./vec2(textureSize(sunlightMap,0));
            float occ=0.;
            for(int i=0;i<8;i++){
              float a=float(i)*2.399963;
              vec2 uv=spot.xy+(float(i)*.20+.2)*vec2(cos(a),sin(a))*stride;
              occ+=smoothstep(.00036,.0016,spot.z-texture2D(sunlightMap,uv).r);
            }
            diffuseColor.rgb*=mix(vec3(1.07,1.04,.99),vec3(.48,.57,.69),occ/8.);`);
        };
      }
    }
    const target=new T.Vector3(-44,4,-3);
    lightCamera.position.copy(target).add(new T.Vector3(-.62,evening?.42:1.22,.47).normalize().multiplyScalar(540));
    lightCamera.lookAt(target);lightCamera.updateMatrixWorld();
    lightSpace.multiplyMatrices(lightCamera.projectionMatrix,lightCamera.matrixWorldInverse);
    const casters=new T.Scene();
    for(const mesh of exterior){
      if(mesh.name.startsWith('ground_')||mesh.name==='plinth')continue;
      const shadow=new T.Mesh(mesh.geometry,new T.MeshDepthMaterial({
        side:T.DoubleSide,map:mesh.material.map,alphaTest:mesh.material.alphaTest
      }));
      casters.add(shadow);
    }
    gl.setRenderTarget(sunTarget);gl.render(casters,lightCamera);gl.setRenderTarget(null);
    for(const mesh of casters.children)mesh.material.dispose();
    sunlight=evening;
  }
  const size=new T.Vector2();
  const target=new T.WebGLRenderTarget(1,1,{depthTexture:new T.DepthTexture(1,1)});
  const post=new T.Scene(),lens=new T.OrthographicCamera(-1,1,1,-1,0,1);
  const u={image:{value:target.texture},dep:{value:target.depthTexture},pixel:{value:size},
    zRange:{value:new T.Vector2()},evening:{value:0},radius:{value:1}};
  post.add(new T.Mesh(new T.PlaneGeometry(2,2),new T.ShaderMaterial({
    uniforms:u,depthWrite:false,depthTest:false,
    vertexShader:'varying vec2 v;void main(){v=uv;gl_Position=vec4(position.xy,0.,1.);}',
    fragmentShader:`varying vec2 v;
      uniform sampler2D image,dep;
      uniform vec2 pixel,zRange;
      uniform float evening,radius;
      float depth(vec2 x){return zRange.x*zRange.y/(zRange.y-texture2D(dep,x).r*(zRange.y-zRange.x));}
      void main(){
        float z=depth(v);
        vec3 c=texture2D(image,v).rgb;
        vec2 dx=vec2(pixel.x,0.),dy=vec2(0.,pixel.y);
        vec3 avg=(texture2D(image,v+dx).rgb+texture2D(image,v-dx).rgb+
          texture2D(image,v+dy).rgb+texture2D(image,v-dy).rgb)*.25;
        c=mix(c,avg,.16);
        float occ=0.;
        float r=clamp(radius/z,.002,.08);
        for(int i=0;i<8;i++){
          float a=float(i)*2.39996;
          vec2 o=r*(.14+.114*float(i))*vec2(cos(a)*pixel.x/pixel.y,sin(a));
          float l=z-depth(v-o),h=z-depth(v+o);
          occ+=smoothstep(.01,.36,(l+h)/radius)*(1.-smoothstep(.8,3.4,max(l,h)/radius));
        }
        c*=1.-.53*occ/8.;
        float lum=dot(c,vec3(.2126,.7152,.0722));
        c=mix(vec3(lum),c,1.11);
        c=mix(c,c*vec3(1.09,.72,.51)+vec3(.015,.014,.044)*(1.-lum),evening);
        c*=1.08-.37*dot(v-.5,v-.5);
        c=max(vec3(0.),c);
        gl_FragColor=vec4(c,1.);
        #include <colorspace_fragment>
      }`
  })));
  function resize(){
    const w=Math.max(1,canvas.clientWidth),h=Math.max(1,canvas.clientHeight);
    const ratio=Math.min(devicePixelRatio*1.15,2,2240/w,1540/h);
    gl.setPixelRatio(ratio);gl.setSize(w,h,false);cam.aspect=w/h;
    gl.getDrawingBufferSize(size);target.setSize(size.x,size.y);size.set(1/size.x,1/size.y);
  }
  resize();
  return {cam,scene,resize,
    draw(mode,center,half,evening,exterior){
      if(sunlight!==evening)shadows(exterior,evening);
      const indoors=mode==='walk';
      sky.visible=indoors;stage.visible=!indoors;
      if(indoors){
        sky.position.copy(cam.position);sky.scale.setScalar(cam.far*.86);
        sky.material.uniforms.evening.value=evening;
      }else{
        stage.position.copy(center);
        stage.material.uniforms.halfSize.value.copy(half);
        stage.material.uniforms.pad.value=mode==='slice'?Math.max(1,half.length()/10):13;
      }
      sun.color.set(evening?0xffbb7b:0xfff4d6);
      u.zRange.value.set(cam.near,cam.far);u.evening.value=evening;
      u.radius.value=indoors?.105:mode==='slice'?.35:2.7;
      cam.updateProjectionMatrix();cam.updateMatrixWorld();
      gl.setRenderTarget(target);gl.render(scene,cam);
      gl.setRenderTarget(null);gl.render(post,lens);
    }};
}
