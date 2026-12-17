// SDD-117 AC-1b. Homepage visual only. The survey and replay viewers own their sensor layouts.
import * as T from 'three';

export function mountMid360({base,mast,group,shape,mat,box,cyl,carbon,dark,silver,amber}) {
  // SDD-136 xle_lidar in base_link (m), fixed independently of camera pan and tilt.
  const origin=new T.Vector3(-.011,-.02329,1.34412);
  const sensor=group(mast);
  sensor.name='Livox MID-360';
  sensor.position.copy(mast.worldToLocal(base.localToWorld(origin)));
  // Model in mm from the mounting face. Point-cloud origin O is 47 mm above it.
  sensor.scale.setScalar(.001);
  const foot=group(sensor,0,0,-47);
  const alloy=mat(0x818c99,.66,.33),rubber=mat(0x141c23,.12,.62);
  const optic=mat(0x080f2e,.56,.105);
  box(foot,alloy,0,0,3,65,65,6,2);
  box(foot,alloy,0,0,16,62,47,31,5);
  for(let i=-4;i<=4;i++) {
    box(foot,alloy,i*7.4,0,17,3.2,65,30,1.55);
  }
  box(foot,alloy,29,0,16,7,64,30,3);
  const face=document.createElement('canvas');
  face.width=384;face.height=80;
  const ink=face.getContext('2d');
  ink.fillStyle='#243342';
  ink.font='bold 72px Arial';
  ink.textAlign='center';
  ink.fillText('MID-360',192,66);
  const print=new T.CanvasTexture(face);
  print.colorSpace=T.SRGBColorSpace;
  const label=shape(foot,new T.PlaneGeometry(39,8),
    new T.MeshStandardMaterial({map:print,transparent:true}),32.56,0,16);
  label.rotation.set(Math.PI/2,0,Math.PI/2,'ZYX');
  label.castShadow=false;
  for(const side of [-1,1])for(const y of [-28,28]){
    cyl(foot,silver,side*28,y,6.4,2.5,1.4,'z',16);
    cyl(foot,carbon,side*28,y,7.2,1.2,.25,'z',6);
  }
  cyl(foot,dark,0,0,32,25,2,'z',64);
  cyl(foot,silver,0,0,35.7,24.8,6,'z',64);
  for(let i=0;i<64;i++){
    const a=i*Math.PI/32;
    box(foot,alloy,24.9*Math.cos(a),24.9*Math.sin(a),35.7,1,1.2,5.7,.3).rotation.z=a;
  }
  cyl(foot,carbon,0,0,39,22.1,1.1,'z',64);
  const dome=shape(foot,new T.SphereGeometry(21,64,24,0,Math.PI*2,0,Math.PI/2),optic,0,0,39);
  dome.rotation.x=Math.PI/2;

  // Illustrative rigid clamp and rear support, clear of the articulated camera.
  box(foot,dark,-9,0,-6,102,78,7,2);
  box(foot,amber,0,0,-1.25,69,69,2.5,1);
  for(const x of [-47,36])for(const y of [-31,31]){
    cyl(foot,silver,x,y,-1.5,3.6,2,'z',16);
    cyl(foot,carbon,x,y,-.4,1.6,.3,'z',6);
  }
  box(foot,dark,-19,23,-194,29,48,34,4);
  box(foot,alloy,-41,23,-194,20,44,30,3);
  box(foot,silver,-46,23,-100,20,22,190,2);
  for(const sign of [-1,1]){
    box(foot,dark,-46,23+sign*11,-99,6,1,172,.3);
    box(foot,dark,-46+sign*10,23,-99,1,6,172,.3);
  }
  box(foot,dark,-46,23,-16,25,27,16,2);
  for(const z of [-13,-182])cyl(foot,silver,-46,8,z,3,4,'y',12);
  cyl(foot,silver,-35,0,14.3,7,12,'x');
  cyl(foot,rubber,-46,0,14.3,6,12,'x');
  const path=new T.CatmullRomCurve3([[-51,0,14.3],[-68,0,13],[-76,0,-6],[-63,0,-35],
    [-46,7,-57],[-46,7,-160],[-42,3,-189],[-22,3,-217],[-11,3,-232]].map(p=>new T.Vector3(...p)));
  shape(foot,new T.TubeGeometry(path,36,2.7,8,false),rubber,0,0,0);
  for(const z of [-67,-153])box(foot,carbon,-46,20,z,22,32,5,1);
  return sensor;
}
