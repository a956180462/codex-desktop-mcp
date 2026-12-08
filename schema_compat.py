"""Portable model-facing JSON schemas; native desktop validates actual inputs."""
from copy import deepcopy
import json


def portable_schema(schema):
    root=deepcopy(schema)

    def visit(node, trail=()):
        if not isinstance(node,dict):
            return deepcopy(node)
        if '$ref' in node:
            ref=node['$ref']
            if not ref.startswith('#/'):
                raise ValueError('Desktop schema contains a non-local reference')
            target=root
            for part in ref[2:].split('/'):
                target=target[part.replace('~1','/').replace('~0','~')]
            if ref in trail:
                # This desktop uses recursion for its arbitrary-JSON definition.
                # Any JSON instance is valid there; {} is equivalent, not a depth cap.
                kinds={v.get('type') for v in target.get('anyOf',[])}
                if kinds=={'string','number','boolean','null','array','object'}:
                    return {}
                raise ValueError('Unsupported recursive desktop schema')
            merged=deepcopy(target)
            merged.update({k:v for k,v in node.items() if k!='$ref'})
            return visit(merged,trail+(ref,))
        value={}
        for key,item in node.items():
            if key in ('$defs','definitions','$schema'):
                continue
            if key=='const':
                value['enum']=[deepcopy(item)]
            elif key in ('properties','patternProperties'):
                value[key]={name:visit(child,trail) for name,child in item.items()}
            elif key in ('anyOf','oneOf','allOf'):
                value['anyOf' if key=='oneOf' else key]=[visit(child,trail) for child in item]
            elif key in ('items','additionalProperties','propertyNames','not','if','then','else') and isinstance(item,dict):
                value[key]=visit(item,trail)
            else:
                value[key]=deepcopy(item)
        return value

    def object_union(node):
        branches=node.get('anyOf')
        if not branches:
            return node
        branches=[object_union(branch) for branch in branches]
        if not all(branch.get('type')=='object' or 'properties' in branch for branch in branches):
            return node
        properties={}
        for branch in branches:
            for name,definition in branch.get('properties',{}).items():
                properties.setdefault(name,[]).append(definition)
        merged={}
        for name,definitions in properties.items():
            unique={json.dumps(item,sort_keys=True):item for item in definitions}
            variants=list(unique.values())
            if len(variants)==1:
                merged[name]=variants[0]
            elif all(v.get('type')=='string' and 'enum' in v for v in variants):
                enums=list(dict.fromkeys(x for v in variants for x in v['enum']))
                merged[name]={'type':'string','enum':enums}
            else:
                merged[name]={'anyOf':variants}
        required=set(branches[0].get('required',[]))
        for branch in branches[1:]:
            required.intersection_update(branch.get('required',[]))
        result={k:v for k,v in node.items() if k not in ('anyOf','required','properties')}
        result.update({'type':'object','properties':merged,'required':sorted(required)})
        return result

    value=object_union(visit(root))
    value.setdefault('type','object')
    value.setdefault('properties',{})
    return value
