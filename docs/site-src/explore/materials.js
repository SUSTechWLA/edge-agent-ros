import * as T from 'three';
import {dressTables} from './venues.js';
// SDD-133. Registered meshes use metre-scale surfaces and baked vertex colours.
const vs=`
attribute vec4 surfaceId;
varying vec4 tag;
varying vec3 wp;varying vec3 col;
void main(){
  tag=surfaceId;
  wp=(modelMatrix*vec4(position,1.)).xyz;col=color.rgb;
  gl_Position=projectionMatrix*viewMatrix*vec4(wp,1.);
}`;
const fs=`
varying vec4 tag;
varying vec3 wp;varying vec3 col;
uniform vec3 oak,paint,plaster;uniform float floorY,topY,finish,light,level;
uniform vec2 entry;
float hash(vec2 p){
  vec3 p3=fract(vec3(p.xyx)*.1031);p3+=dot(p3,p3.yzx+33.33);return fract((p3.x+p3.y)*p3.z);
}
float noise(vec2 p){
  vec2 k=floor(p),u=fract(p);u=u*u*(3.-2.*u);
  return mix(mix(hash(k),hash(k+vec2(1,0)),u.x),mix(hash(k+vec2(0,1)),hash(k+1.),u.x),u.y);
}
float vein(vec2 p){return noise(p)+.5*noise(2.27*p)+.25*noise(p*4.8);}
float grid(vec2 uv,float width){
  vec2 a=min(fract(uv),1.-fract(uv));
  vec2 f=max(fwidth(uv),vec2(.00001));
  vec2 e=(1.-smoothstep(vec2(width),width+f,a))*clamp(.02/f,0.,1.);
  return max(e.x,e.y);
}
vec3 lumber(vec2 u){
  vec2 t=u*vec2(2.,28.);float v=noise(u*4.);
  return oak*(.65+.43*vein(t+v*1.24)+.067*sin(t.y*7.+v*5.));
}
void main(){
  vec3 N=normalize(cross(dFdx(wp),dFdy(wp)));
  vec3 V=normalize(cameraPosition-wp);
  vec2 uv=abs(N.y)>.8?wp.xz:(abs(N.z)>.6?wp.xy:wp.zy);
  float y=wp.y-floorY;vec3 c=col;
  float lum=dot(c,vec3(.2126,.7152,.0722));
  float gloss=.04,grain=noise(uv*243.)-.5;
  vec3 base=vec3(.625,.625,.56);
  bool isFloor=abs(N.y)>.8&&y>-.04&&y<.009&&floorY<wp.y+.02;
  if(isFloor&&lum>.40){
    float f=finish;
    vec2 v=wp.xz;
    if(f<.5){
      vec2 p=v/vec2(1.33,.172);p.x+=floor(p.y)*.43;
      c=lumber(v+floor(p.y)*.39)*(.93+.14*hash(floor(p)))*(1.-.6*grid(p,.006));
      gloss=.12;
    }else if(f<1.5){
      c=mix(plaster,vec3(.87),.43)*(1.-.34*grid(v/.58,.003))*(.974+grain*.043);
      gloss=.21;
    }else if(f<2.5){
      c=mix(plaster,vec3(.52,.53,.51),.57)*(.90+grain*.23+.13*noise(v*83.));
      c*=1.-.34*grid(v/1.22,.0015);gloss=.11;
    }else if(f<3.5){
      c=(.31*plaster+.04)*(.78+.20*vein(v*2.)+grain*.11)*(1.-.29*grid(v/2.3,.001));
      gloss=.07;
    }else if(f<4.5){
      vec2 p=v/.49;
      c=(paint*.21+vec3(.045,.055,.063))*(.91+grain*.44+.12*hash(floor(p)))*(1.-.24*grid(p,.005));
    }else if(f<5.5){
      vec2 p=mat2(.707,-.707,.707,.707)*v/.325;
      c=mix(plaster,oak,.67+.1*hash(floor(p)))*(.94+.067*grain);
      if(mod(floor(p.x)+floor(p.y),2.)>0.)c=mix(c,plaster,.62);
      c=mix(c,vec3(.77),grid(p,.013)*.8);
    }else{
      float n=vein(v*.7+vein(v*.9)*.98);
      c=mix(plaster,vec3(.21),.24+.15*smoothstep(.92,1.,n)-.14*smoothstep(1.,1.08,n));
      c*=1.-.49*grid(v/1.35,.0018);gloss=.23;
    }
  }else if(y<.02&&y>=0.&&lum<.36){
    c*=.75+.06*grain+.22*noise(wp.xz*124.);
  }else if(wp.y>topY-.21&&lum>.55&&lum<.94){
    c=mix(vec3(.68),plaster,.36)*(1.-.31*grid(uv/vec2(1.2,.6),.002));
  }else if(c.r>c.b*1.72&&c.r>.23&&c.g>c.b*1.39){
    c=lumber(uv)*mix(.61,1.12,smoothstep(.26,.59,c.r));gloss=.086;
  }else if(lum>.63&&lum<.8){
    c=plaster*(.98+.045*grain);
    if(y<.97)c=mix(c,oak,.75)*(1.-.36*grid(uv/vec2(.17,2.),.004));
    if(abs(y-.98)<.026)c=oak*.37;
    if(abs(y-1.025)<.021)c=paint;
  }else if(distance(c,vec3(.162,.352,.44))<.062){
    vec3 r=reflect(-V,N);
    c=mix(vec3(.053,.102,.129),vec3(.50,.76,.91),smoothstep(-.55,.44,r.y));
    c+=.07*noise(uv*vec2(5.,.4))+.055*pow(1.-abs(dot(V,N)),3.);
    gloss=.25;
  }else if(max(c.r,max(c.g,c.b))-min(c.r,min(c.g,c.b))>.16&&c.g>.052){
    c=mix(c,paint,.7);gloss=.09;
  }else c*=.985+grain*.023;
  float surface=floor(tag.x*255.+.5);
  vec2 st=tag.yz;
  vec2 rim=min(st,1.-st);
  if(surface==1.){
    float u=(st.x-.5)*tag.w*63.75;
    // Gallery triptych. Fine frame, warm halo, layered ridges and setting sun.
    vec2 card=vec2(u,y-1.76);
    if(abs(card.x)<1.21&&abs(card.y)<.72){
      vec2 q=vec2(abs(fract(card.x/.748+.5)-.5)*.748,abs(card.y));
      float edge=max(q.x-.329,q.y-.582);
      if(edge<0.&&abs(u)<1.1){
        c=vec3(.026,.048,.059);
        if(edge<-.019){
          c=mix(vec3(.81,.73,.59),plaster,.46);
          float seed=level*.43+finish+dot(N,vec3(1.,0.,.65));
          if(length(card-vec2(.51*sin(seed),.23))<.17)c=vec3(.91,.33,.096);
          for(int i=0;i<3;i++){
            float f=float(i);
            if(card.y<.164*sin(u*3.8+seed+f)+.087*sin(u*6.+f)-.185*f)
              c=mix(paint,vec3(.018,.075,.11),.32*f+.16);
          }
        }
      }else c+=vec3(.12,.094,.067)*exp(-max(0.,edge)*25.);
    }
  }else if(surface==2.||surface==6.){
    vec3 r=reflect(-V,N);
    float horizon=smoothstep(-.23,.38,r.y);
    float streak=abs(fract(.48*(r.x-r.z)+.21*r.y)-.5);
    c=mix(vec3(.058,.104,.128),vec3(.34,.56,.71),horizon);
    c+=.12*smoothstep(.25,.45,streak)+.105*exp(-abs(streak-.16)*65.);
    c+=.09*smoothstep(.46,.7,r.y)+.023*grain;
    c*=.54+.46*smoothstep(0.,.052,min(rim.x,rim.y));
    if(surface==2.){
      if(abs(st.y-.36)<.096||abs(st.y-.52)<.012)c=mix(c,plaster,.5);
    }else{
      c+=.074*max(0.,r.y);
      if(st.y>.84)c*=.73+.17*smoothstep(.0,.1,fract(st.y*62.));
    }
    gloss=.29;
  }else if(surface==3.){
    c=vec3(.025,.042,.058);
    if(rim.x>.035&&rim.y>.065){
      c+=.046*vec3(.42,1.,1.)*(1.-grid(st*vec2(9.,5.),.004));
      float trace=.51+.13*sin(13.*st.x)+.093*sin(28.*st.x+level);
      c+=vec3(.18,.68,.65)*(1.-smoothstep(.012,.032,abs(st.y-trace)));
      if(abs(st.y-.808)<.022&&st.x<.44)c+=vec3(.38,.65,.73);
    }
  }else if(surface==5.){
    c*=.76+.22*smoothstep(.0,.05,min(rim.x,rim.y))+.055*noise(st*vec2(81.,2.));
  }
  vec2 p=wp.xz;
  float lightPool=exp(-2.7*dot(fract(p/3.)-.5,fract(p/3.)-.5));
  float day=exp(-length(p-entry)*.24);
  float ambient=.57+.18*max(N.y,0.)+.1*dot(N,normalize(vec3(.46,.87,.27)))+.22*lightPool;
  float ao=abs(N.y)<.5?mix(.47,1.,smoothstep(0.,.38,y)):1.;
  vec3 L=vec3(1.04,.99,.92)*ambient*light+vec3(.48,.60,.73)*day+.08;
  c=c*L*ao+vec3(gloss)*pow(1.-clamp(dot(N,V),0.,1.),4.);
  if(N.y>.8&&isFloor){
    vec3 r=reflect(-V,N);vec2 ref=p+(topY-wp.y)*r.xz/max(.14,r.y);
    vec2 u=abs(fract(ref/vec2(2.8,3.6))-.5);
    c+=gloss*.61*light*exp(-dot(u*vec2(11.,3.),u*vec2(11.,3.)));
  }
  if(lum>.95)c=vec3(1.29,1.17,.94)*light;
  if(surface==4.){
    c=vec3(1.52,1.38,1.19)*light*(.9+.1*smoothstep(.03,.19,fract(st.x*13.)));
    if(rim.y<.076||rim.x<.013)c=vec3(.074,.108,.124);
  }
  gl_FragColor=vec4(c,1.);
  #include <colorspace_fragment>
}`;

// Match the indexed boxes / ribbon quads of the architectural export. Unrecognised
// or clipped triangles keep their original finish. All dimensions are in metres.
const box=[0,2,1,0,3,2,4,5,6,4,6,7,0,1,5,0,5,4,1,2,6,1,6,5,2,3,7,2,7,6,3,0,4,3,4,7];
const quad=[0,1,2,0,2,3];
function detail(mesh,floor,style){
  const g=mesh.geometry;
  if(!g.index||g.hasAttribute('surfaceId'))return;
  const pos=g.attributes.position,indices=g.index.array;
  const tags=new Uint8Array(pos.count*4),tables=[];
  const d=(a,b)=>Math.hypot(pos.getX(b)-pos.getX(a),pos.getZ(b)-pos.getZ(a));
  const close=(a,b)=>Math.abs(a-b)<.002;
  for(let i=0;i<indices.length;i+=3){
    const k=indices[i];
    const matches=(v,j)=>indices[i+j]===k+v;
    const bottom=pos.getY(k)-floor;
    const width=d(k,k+1);
    let type=0,span=width,len=8;
    if(indices[i+1]===k+2&&box.every(matches)){
      const depth=d(k,k+3),height=pos.getY(k+4)-pos.getY(k);
      i+=33;
      if(close(width,.1)&&depth>2.9&&height>2.3&&close(bottom,0)){
        type=1;span=depth; // Art panel on the long dimension of a partition.
      }else if(close(height,1.04)&&close(bottom,1.08)&&close(depth,.025)){
        type=2; // Frosted glass.
      }else if(close(width,.73)&&close(height,.42)&&close(bottom,.97)){
        type=3; // Studio monitor.
      }else if(close(height,.013)&&(close(depth,.33)||close(depth,.11))){
        type=4; // Recessed light diffuser.
      }else if(close(depth,.058)&&close(height,1.81)){
        type=5; // Cabinet.
      }else{
        const kind=close(width,2.55)&&close(bottom,.735)?'meeting':
          close(width,1.74)&&close(bottom,.72)?'studio':
          close(width,1.2)&&close(bottom,.34)?'lounge':null;
        if(kind)tables.push({
          kind,floor,x:(pos.getX(k)+pos.getX(k+2))*.5,y:pos.getY(k+4),
          z:(pos.getZ(k)+pos.getZ(k+2))*.5,
          yaw:Math.atan2(pos.getZ(k)-pos.getZ(k+1),pos.getX(k+1)-pos.getX(k))
        });
        continue;
      }
    }else if(close(bottom,.952)&&quad.every(matches)&&pos.getY(k+2)-pos.getY(k)>.5){
      type=6;len=4;i+=3; // Exterior window lining.
    }else continue;
    for(let v=0;v<len;v++){
      const at=(k+v)*4;
      tags[at]=type;
      tags[at+1]=(type===1?v%4>=2:v%4===1||v%4===2)?255:0;
      tags[at+2]=(type===4||len===4?v%4>=2:v>=4)?255:0;
      tags[at+3]=Math.min(255,Math.round(span*4));
    }
  }
  g.setAttribute('surfaceId',new T.Uint8BufferAttribute(tags,4,true));
  dressTables(mesh,tables,style);
}

export function surfaces(model,data){
  const materials=new Map();
  const light={value:1.};
  const groups={};
  model.traverse(m=>{
    if(!m.isMesh)return;
    const n=m.name,match=n.match(/^(?:rooms|lid)([A-Za-z0-9]+)_(\d+)(Cap)?$/);
    if(!match){
      if(m.material.map)m.material.map.anisotropy=8;
      if(n.startsWith('ground_')){
        const src=m.material.clone();
        src.onBeforeCompile=shader=>{
          shader.vertexShader='varying vec3 site;\n'+shader.vertexShader.replace('#include <begin_vertex>','#include <begin_vertex>\nsite=position;');
          shader.fragmentShader='varying vec3 site;\n'+shader.fragmentShader.replace('#include <color_fragment>',`#include <color_fragment>
            vec2 p=site.xz*233.;
            float grain=fract(52.982*fract(dot(floor(p),vec2(.06711056,.00583715))));
            diffuseColor.rgb*=.955+.116*grain;
            diffuseColor.rgb=mix(diffuseColor.rgb,vec3(.49,.59,.65),smoothstep(36.,165.,length(cameraPosition-site))*.09);`);
        };
        m.material=src;
      }
      return;
    }
    const [,k,l,cap]=match,item=data.rooms[k],s=item.style,id=k+'_'+l;
    const [floor,top]=item.heights[Number(l)-1];
    detail(m,floor,s);
    if(!materials.has(id)){
      const color=name=>({value:new T.Color('#'+s[name])});
      materials.set(id,new T.ShaderMaterial({vertexShader:vs,fragmentShader:fs,vertexColors:true,side:T.DoubleSide,
        uniforms:{light,oak:color('timber'),paint:color('accent'),plaster:color('plaster'),entry:{value:new T.Vector2(item.door.center[0],-item.door.center[1])},
          level:{value:Number(l)},finish:{value:s.finish},floorY:{value:floor},topY:{value:top}}}));
    }
    m.material=materials.get(id);
    (groups[id]??={})[cap?'cap':'space']=m;
  });
  return {groups,light};
}
