"""Bake the SO-101 collision scene independently of the high-resolution display meshes."""
import xml.etree.ElementTree as ET

import mujoco
import numpy as np

from sim.engine import model_spec


def numbers(values):
    return ' '.join(format(float(x), '.10g') for x in np.ravel(values))


def build_scene():
    spec = model_spec()
    model = spec.compile()
    root = ET.fromstring(spec.to_xml())
    ET.SubElement(root, 'size', memory='512K')
    assets = root.find('asset')
    colliders = set()
    for i, geom in enumerate(root.findall('.//worldbody//geom')):
        if 'mesh' not in geom.attrib:
            continue
        if model.geom_contype[i] or model.geom_conaffinity[i]:
            colliders.add(geom.get('mesh'))
        else:
            # Keep the original mesh frame for the Three.js renderer.
            del geom.attrib['mesh']
            geom.attrib.update(type='sphere', size='.001', pos=numbers(model.geom_pos[i]),
                               quat=numbers(model.geom_quat[i]))
    # Keep extreme points of each collision surface in the source mesh frame.
    k = np.arange(128)
    z = 1 - 2 * (k + .5) / len(k)
    angle = k * np.pi * (3 - np.sqrt(5))
    radius = np.sqrt(1 - z*z)
    directions = np.vstack([np.stack([radius*np.cos(angle), radius*np.sin(angle), z], axis=1),
                            np.eye(3), -np.eye(3)])
    for mesh in assets.findall('mesh'):
        name = mesh.get('name')
        if name not in colliders:
            assets.remove(mesh)
            continue
        i = model.mesh(name).id
        start = model.mesh_vertadr[i]
        vertices = model.mesh_vert[start:start + model.mesh_vertnum[i]]
        rot = np.empty(9)
        mujoco.mju_quat2Mat(rot, model.mesh_quat[i])
        source = vertices @ rot.reshape(3, 3).T + model.mesh_pos[i]
        indices = np.unique(np.argmax(source @ directions.T, axis=0))
        mesh.attrib = {'name': name, 'vertex': numbers(source[indices])}
    xml = ET.tostring(root, encoding='unicode')
    compact = mujoco.MjModel.from_xml_string(xml)
    assert compact.ngeom == model.ngeom and np.array_equal(compact.geom_group, model.geom_group)
    return xml
