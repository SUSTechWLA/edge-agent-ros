// SDD-117 AC-1d. Mechanical proposal for the homepage only. No calibrated TFs.
import * as T from 'three';

export function mountRig({base,mast,group,shape,mat,box,cyl,carbon,dark,silver,amber,teal}) {
  // The only transform from base_link (m) to the fixed head (mm). +X forward, +Y left, +Z up.
  const origin=new T.Vector3(-.011,0,1.365);
  const rig=group(mast);
  rig.name='Fixed sensor bracket';
  rig.position.copy(mast.worldToLocal(base.localToWorld(origin)));
  rig.scale.setScalar(.001);
  const lidar=group(rig);
  lidar.name='Livox MID-360';
  const rgb=group(rig,6,0,-76);
  rgb.name='Fixed RGB';
  const rgbWindow=group(rgb,41,0,0); // Front glass reference, NOT the calibrated optical centre.
  const foot=group(lidar,0,0,-47);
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

  cyl(foot,dark,0,0,32,25,2,'z',64);
  cyl(foot,silver,0,0,35.7,24.8,6,'z',64);
  for(let i=0;i<64;i++){
    const a=i*Math.PI/32;
    box(foot,alloy,24.9*Math.cos(a),24.9*Math.sin(a),35.7,1,1.2,5.7,.3).rotation.z=a;
  }
  cyl(foot,carbon,0,0,39,22.1,1.1,'z',64);
  const dome=shape(foot,new T.SphereGeometry(21,64,24,0,Math.PI*2,0,Math.PI/2),optic,0,0,39);
  dome.rotation.x=Math.PI/2;

  // One load path through the bracket for each sensor. No camera load on the LiDAR housing.
  const anodized=mat(0x354955,.66,.28),edge=mat(0x697e87,.68,.32);
  const bolt=(x,y,z,axis,sign)=>{
    cyl(rig,silver,x,y,z,3.3,1.5,axis,24);
    cyl(rig,carbon,x+(axis==='x'?sign:0),y+(axis==='y'?sign:0),z+(axis==='z'?sign:0),1.55,.6,axis,6);
  };
  // 124 x 126 x 5 metal deck, x = [-82,42]. Flat contact at z = -47.
  box(rig,anodized,-20,0,-49.5,124,126,5,1);
  for(const side of [-1,1]){
    box(rig,amber,-16,62.96*side,-49.5,92,.2,1.1,.08);
    for(const x of [-43,9]){
      cyl(rig,silver,x,side*39,-47,3.3,.08,'z',24);
      cyl(rig,carbon,x,side*39,-46.94,1.5,.08,'z',6);
    }
    // Short web with a through-opening. Rear access remains open for camera screws and USB.
    const profile=new T.Shape();
    profile.moveTo(-56,-52);profile.lineTo(16,-52);profile.lineTo(16,-96);
    profile.lineTo(-35,-96);profile.lineTo(-56,-85);profile.closePath();
    const bore=new T.Path();
    bore.absarc(-14,-74,13,0,Math.PI*2,true);
    profile.holes.push(bore);
    const web=shape(rig,new T.ExtrudeGeometry(profile,{depth:6,bevelEnabled:false}),anodized,0,side*39+3,0);
    web.rotation.x=Math.PI/2;
    box(rig,edge,2,side*21,-76,25,6,40,1);
    bolt(2,side*24.75,-76,'y',side);
  }
  box(rig,anodized,-10,0,-99,72,90,6,1.2);
  box(rig,amber,26,0,-99,.25,66,1.5,.1);
  box(rig,edge,6,0,-95,30,36,2,.4);

  // A single 30 mm square rear rail leaves the side views open at full pan.
  // Both shoes meet the stationary column's rear face (x = -27 mm in base_link).
  // Cable passage through the back of the bridge, above the square tube.
  for(const side of [-1,1])box(rig,anodized,-66,side*30,-77,20,30,50,1);
  for(const z of [-58,-96])box(rig,anodized,-66,0,z,20,30,12,1);
  box(rig,anodized,-66,0,-265,30,30,326,1.2);
  for(const side of [-1,1]){
    box(rig,edge,-66,side*15,-260,7,.5,300,.2);
    for(const z of [-68,-85])bolt(-76.75,side*39,z,'x',-1);
  }
  for(const z of [-340,-414]){
    box(rig,dark,-33.5,0,z,35,30,26,1);
    for(const y of [-9,9])bolt(-81.75,y,z,'x',-1);
  }

  // Standalone forward colour camera, 36 mm square case and a short lens barrel.
  // The mechanical envelope is provisional until the lens and connector are selected.
  box(rgb,dark,0,0,0,34,36,36,2);
  box(rgb,edge,15,0,0,4,35,35,1.2);
  for(const y of [-14,14])for(const z of [-14,14]){
    cyl(rgb,silver,17.6,y,z,1.65,1.2,'x',16);
    cyl(rgb,carbon,18.25,y,z,.85,.15,'x',6);
  }
  cyl(rgb,carbon,22,0,0,14,10,'x',48);
  cyl(rgb,amber,27,0,0,14,1.6,'x',48);
  cyl(rgb,carbon,33,0,0,13,11,'x',48);
  cyl(rgb,anodized,37.5,0,0,12.8,2,'x',48);
  cyl(rgb,carbon,39,0,0,11,1,'x',48);
  cyl(rgb,mat(0x156e86,.45,.1),39.75,0,0,9,.5,'x',48);
  cyl(rgb,optic,40.25,0,0,6,.5,'x',48);
  cyl(rgb,teal,40.75,-3,3,1.25,.5,'x',24);

  function cable(points,r){
    const curve=new T.CatmullRomCurve3(points.map(p=>new T.Vector3(...p)));
    shape(rig,new T.TubeGeometry(curve,56,r,10,false),rubber,0,0,0);
  }
  cyl(rig,silver,-37,0,-32.7,7,10,'x');
  cyl(rig,rubber,-52,0,-32.7,6,20,'x');
  cable([[-62,0,-32.7],[-88,3,-33],[-104,5,-48],[-103,5,-70],[-91,5,-99],
    [-87,5,-125],[-87,5,-324],[-87,5,-412],[-75,5,-451],[-20,5,-467]],3);
  box(rig,rubber,-21,0,-76,20,12,7,2);
  cable([[-31,0,-76],[-54,-5,-76],[-76,-6,-76],[-87,-6,-87],
    [-87,-6,-108],[-87,-6,-135],[-87,-6,-324],[-87,-6,-412],[-75,-6,-451],[-20,-6,-467]],2.3);
  for(const z of [-156,-295,-395])box(rig,carbon,-87,0,z,13,26,6,1.3);
  box(rig,rubber,-22,0,-467,12,25,16,3);
  return {rig,lidar,rgb,rgbWindow};
}
