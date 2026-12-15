// SDD-133. Viewer-only, 5 cm cell centres, east/north in metres.
// Four-neighbour BFS cannot slip through two diagonally touching obstacles.
const step = .05;

function mask(data, size) {
  if (typeof data !== 'string' || data.length !== 4*Math.ceil(size/3)) return null;
  try {
    const bytes = Uint8Array.fromBase64 ? Uint8Array.fromBase64(data) :
      Uint8Array.from(atob(data), c => c.charCodeAt(0));
    return bytes.length === size ? bytes : null;
  } catch { return null }
}

export function planRoute(room, x, y) {
  if (!Array.isArray(room?.walk?.shape) || !Array.isArray(room.origin) ||
      !Array.isArray(room.start) || room.start.length!==2 || room.origin.length!==2) return null;
  const [height,width] = room.walk.shape;
  const [east,north] = room.origin;
  if (![width,height].every(v=>Number.isInteger(v) && v>0)) return null;
  const count = width*height;
  // The largest approved floor has 1,716,596 cells. Bound transient allocation.
  if (count>2_000_000 || ![east,north].every(Number.isFinite)) return null;
  if (x===undefined && y===undefined) {
    if (!Array.isArray(room.line) || !Array.isArray(room.line.at(-1))) return null;
    [x,y] = room.line.at(-1);
  }
  const cells = mask(room.walk.data, Math.ceil(count/8));
  if (!cells) return null;
  const free = i => (cells[i>>3] & (1<<(i&7))) !== 0;
  function snap(u,v) {
    if (!Number.isFinite(u) || !Number.isFinite(v)) return -1;
    const col=Math.round((u-east)/step), row=Math.round((v-north)/step);
    if (col<0 || col>=width || row<0 || row>=height) return -1;
    const index=row*width+col;
    return free(index) ? index : -1;
  }
  const start = snap(...room.start), end = snap(x,y);
  if (start<0 || end<0) return null;
  const point = i => [+(east+i%width*step).toFixed(6), +(north+Math.floor(i/width)*step).toFixed(6)];
  if (start===end) return {line:[point(start)], distance:0};

  // On a four-neighbour grid each step flips the checkerboard colour. Two
  // adjacent cells never share a BFS depth, so another predecessor of a
  // queued cell is an equally short alternative. Prefer fewer bends locally.
  const from=new Uint8Array(count), runs=new Int32Array(count), queue=new Uint32Array(count);
  let tail=1;
  queue[0]=start;
  function visit(i,dir,prev) {
    if (runs[i]<0 || !free(i)) return;
    const cost=runs[prev]+(from[prev]===dir?0:1);
    if (runs[i]===0) queue[tail++]=i;
    else if (cost>=runs[i]) return;
    from[i]=dir;
    runs[i]=cost;
  }
  for(let head=0; head<tail; head++) {
    const i=queue[head], col=i%width;
    if(i===end) break;
    if(col>0) visit(i-1,1,i);
    if(col<width-1) visit(i+1,2,i);
    if(i>=width) visit(i-width,3,i);
    if(i<count-width) visit(i+width,4,i);
    runs[i]=-1; // Settled. Keep only the parent direction.
  }
  if (!from[end]) return null;

  // Keep every turn. A straight chord across a bend can cut through a wall.
  const line=[point(end)], back=[0,1,-1,width,-width];
  let length=0, dir=from[end];
  for(let i=end; i!==start; i+=back[dir]) {
    if (dir!==from[i]) line.push(point(i));
    dir=from[i];
    length++;
  }
  line.push(point(start));
  return {line:line.reverse(), distance:length/20};
}
