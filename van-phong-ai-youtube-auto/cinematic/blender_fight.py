import bpy, os, sys, math
from mathutils import Vector

def arg(k,d):
    a=sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else []
    for i,v in enumerate(a[:-1]):
        if v==k: return a[i+1]
    return d
OUT=os.path.abspath(arg("--output","output/frames/frame_"))
N=max(2,int(arg("--frames","120")))
W=int(arg("--width","480")); H=int(arg("--height","270"))
os.makedirs(os.path.dirname(OUT),exist_ok=True)
bpy.ops.object.select_all(action="SELECT"); bpy.ops.object.delete(use_global=False)

def material(name,c,glow=0):
    m=bpy.data.materials.new(name); m.diffuse_color=(*c,1); m.use_nodes=True
    p=m.node_tree.nodes.get("Principled BSDF"); p.inputs["Base Color"].default_value=(*c,1)
    p.inputs["Roughness"].default_value=.4
    if glow: p.inputs["Emission Color"].default_value=(*c,1); p.inputs["Emission Strength"].default_value=glow
    return m
BLUE=material("Electric Blue",(.01,.22,1),.7); ORANGE=material("Solar Orange",(1,.12,.01),.7)
FLOOR=material("Dark Arena",(.012,.02,.035))
def ball(name,r,mat):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=12,ring_count=8,radius=r)
    o=bpy.context.object; o.name=name; o.data.materials.append(mat); bpy.ops.object.shade_smooth(); return o
def rod(name,r,mat):
    bpy.ops.mesh.primitive_cylinder_add(vertices=10,radius=r,depth=1)
    o=bpy.context.object; o.name=name; o.data.materials.append(mat); return o
def segment(o,a,b):
    a=Vector(a); b=Vector(b); d=b-a; o.location=(a+b)/2
    o.rotation_mode="QUATERNION"; o.rotation_quaternion=d.to_track_quat("Z","Y"); o.scale=(1,1,d.length)
class Fighter:
    def __init__(self,n,m):
        self.head=ball(n+"_head",.18,m); self.chest=ball(n+"_chest",.07,m)
        self.torso=rod(n+"_torso",.06,m)
        self.arms=[rod(n+"_armL",.04,m),rod(n+"_armR",.04,m)]
        self.legs=[rod(n+"_legL",.05,m),rod(n+"_legR",.05,m)]
        self.objs=[self.head,self.chest,self.torso]+self.arms+self.legs
    def pose(self,f,x,move,face):
        z=.025*math.sin(f*.2); hip=(x,0,1+z); sh=(x,0,1.55+z); head=(x,0,1.88+z)
        hl=(x-.34,0,1.28+z); hr=(x+.34,0,1.28+z); fl=(x-.22,0,.08); fr=(x+.22,0,.08)
        if move=="punch": hr=(x+face*.78,0,1.48+z); hl=(x-face*.18,0,1.34+z)
        if move=="dodge": head=(x-face*.22,0,1.62+z); sh=(x-face*.1,0,1.35+z); hl=(x-.4,0,1.52+z); hr=(x+.3,0,1.52+z)
        if move=="kick": hl=(x-face*.25,0,1.62+z); hr=(x+face*.25,0,1.62+z); fr=(x+face*.78,0,.82)
        if move=="hit": head=(x-face*.25,0,1.7+z); sh=(x-face*.12,0,1.42+z); hl=(x-.42,0,1.7+z); hr=(x+.42,0,1.7+z)
        if move=="jump": hip=(x,0,1.4); sh=(x,0,2); head=(x,0,2.33); hl=(x-.45,0,2); hr=(x+.45,0,2); fl=(x-.3,0,.9); fr=(x+.3,0,.9)
        self.head.location=head; self.chest.location=sh; segment(self.torso,hip,sh)
        segment(self.arms[0],sh,hl); segment(self.arms[1],sh,hr); segment(self.legs[0],hip,fl); segment(self.legs[1],hip,fr)

bpy.ops.mesh.primitive_plane_add(size=100,location=(0,0,-.04)); bpy.context.object.data.materials.append(FLOOR)
for r,m in ((2.5,BLUE),(4,ORANGE)):
    bpy.ops.mesh.primitive_torus_add(major_radius=r,minor_radius=.02,location=(0,0,-.01)); bpy.context.object.data.materials.append(m)
a=Fighter("AZURE",BLUE); b=Fighter("EMBER",ORANGE)
for loc,power,c in (((-3,-4,5),850,(.1,.25,1)),((3,1,4),750,(1,.15,.03)),((0,-5,6),650,(.8,.9,1))):
    bpy.ops.object.light_add(type="AREA",location=loc); l=bpy.context.object; l.data.energy=power; l.data.color=c; l.data.shape="DISK"; l.data.size=5
    l.rotation_euler=(Vector((0,0,1))-l.location).to_track_quat("-Z","Y").to_euler()
bpy.ops.object.camera_add(location=(0,-9,2.8)); cam=bpy.context.object
cam.rotation_euler=(Vector((0,0,1.2))-cam.location).to_track_quat("-Z","Y").to_euler(); cam.data.lens=48; bpy.context.scene.camera=cam
for f in range(1,N+1):
    u=(f-1)/(N-1); x=-1.35+.3*min(1,u*3); y=1.35-.3*min(1,u*3)
    if u<.18: ma,mb="idle","idle"
    elif u<.36: ma,mb="punch","dodge"
    elif u<.56: ma,mb="hit","kick"
    elif u<.76: ma,mb="dodge","punch"
    elif u<.9: ma,mb="hit","jump"
    else: ma,mb="idle","idle"
    a.pose(f,x,ma,1); b.pose(f,y,mb,-1)
    for fighter in (a,b):
        for o in fighter.objs:
            o.keyframe_insert(data_path="location",frame=f)
            o.keyframe_insert(data_path="rotation_quaternion",frame=f)
            o.keyframe_insert(data_path="scale",frame=f)
s=bpy.context.scene; s.frame_start=1; s.frame_end=N; s.render.fps=24
s.render.resolution_x=W; s.render.resolution_y=H; s.render.resolution_percentage=100
s.render.engine="BLENDER_EEVEE"; s.render.image_settings.file_format="PNG"; s.render.filepath=OUT
s.view_settings.view_transform="AgX"; s.render.threads_mode="FIXED"; s.render.threads=4
bpy.ops.render.render(animation=True)
print("STICKMAN PREVIEW DONE",N)
