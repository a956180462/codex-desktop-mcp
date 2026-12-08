"""MCP adapter for the running Codex desktop's native app-tools pipe.

No second App Server, rollout scans, project allowlist, or model overrides.
Desktop owns chat execution; this process only relays its native tools.
"""
from __future__ import annotations
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import time
import uuid

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from jsonschema import Draft202012Validator
from schema_compat import portable_schema

RUNTIME = Path(os.environ.get('CODEX_DESKTOP_MCP_HOME', Path(__file__).resolve().parent / '.local'))
RUNTIME.mkdir(parents=True, exist_ok=True)
(RUNTIME/'state').mkdir(exist_ok=True)
SETTINGS = json.loads((RUNTIME/'desktop.json').read_text(encoding='utf-8'))
CATALOG = {}
JOBS = set()
DB = sqlite3.connect(RUNTIME/'state/desktop-operations.sqlite3')
DB.row_factory = sqlite3.Row
DB.execute('''CREATE TABLE IF NOT EXISTS operations (
 id TEXT PRIMARY KEY, request_id TEXT UNIQUE, fingerprint TEXT, tool TEXT,
 args TEXT, status TEXT, result TEXT, error TEXT, created_at TEXT)''')
DB.commit()


def now():
    return datetime.now(timezone.utc).isoformat()


async def pipe_request(method, params):
    candidates = [SETTINGS['pipe_path']]
    # Desktop generates a new pipe name after restart. Discover only its own
    # native tool pipes; do not start a replacement App Server when unavailable.
    try:
        prefix = chr(92)*2 + '.' + chr(92) + 'pipe' + chr(92)
        candidates += [prefix+name for name in os.listdir(prefix)
                       if name.startswith('codex-app-tools-')]
    except OSError:
        pass
    last_error = None
    for path in dict.fromkeys(candidates):
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        try:
            transport, _ = await asyncio.wait_for(
                asyncio.get_running_loop().create_pipe_connection(lambda: protocol, path), 3)
        except (OSError, TimeoutError) as exc:
            last_error = exc
            continue
        writer = asyncio.StreamWriter(transport, protocol, reader, asyncio.get_running_loop())
        try:
            request = {'jsonrpc':'2.0','id':1,'method':method,'params':params}
            if SETTINGS.get('token'):
                request['token'] = SETTINGS['token']
            payload = json.dumps(request).encode()
            writer.write(struct.pack('<I',len(payload))+payload)
            await writer.drain()
            async with asyncio.timeout(50):
                size = struct.unpack('<I',await reader.readexactly(4))[0]
                if size > 8*1024*1024:
                    raise ValueError('Desktop response exceeds native frame limit')
                result = json.loads(await reader.readexactly(size))
            SETTINGS['pipe_path'] = path
            if 'error' in result:
                raise RuntimeError(str(result['error']))
            return result['result']
        finally:
            writer.close()
    raise ConnectionError(f'Codex desktop is unavailable: {last_error}')


async def native(tool, arguments):
    if tool not in CATALOG:
        listing = await pipe_request('tools/list', {'threadStartKind':'all'})
        CATALOG.update({t['name']:t for t in listing['tools']})
    if tool not in CATALOG:
        raise ValueError(f'Tool is not provided by this desktop version: {tool}')
    result = await pipe_request('tools/call', {
        'namespace':CATALOG[tool]['namespace'],'tool':tool,'arguments':arguments,
        'callerSource':'codex','hostId':SETTINGS.get('caller_host_id','local'),'threadId':SETTINGS['caller_thread_id'],
        'turnId':'remote-mcp','callId':str(uuid.uuid4())})
    if not result.get('success'):
        raise RuntimeError(json.dumps(result,ensure_ascii=False))
    blocks = result.get('contentItems',[])
    if len(blocks)==1 and blocks[0].get('type')=='inputText':
        try:
            return json.loads(blocks[0]['text'])
        except (ValueError,TypeError):
            return {'text':blocks[0]['text']}
    return result


def is_read(tool):
    hint = CATALOG.get(tool, {}).get('annotations', {}).get('readOnlyHint')
    if hint is not None:
        return bool(hint)
    return tool.startswith(('read_','list_','get_','check_'))


def spawn(coro):
    task = asyncio.create_task(coro)
    JOBS.add(task)
    task.add_done_callback(JOBS.discard)


async def dispatch(operation_id):
    row = DB.execute('SELECT * FROM operations WHERE id=?',(operation_id,)).fetchone()
    if row['status']!='queued':
        return
    claimed = DB.execute("UPDATE operations SET status='dispatching' WHERE id=? AND status='queued'",(operation_id,))
    DB.commit()
    if claimed.rowcount != 1:
        return
    try:
        baseline = None
        baseline_was_active = False
        if row['tool']=='send_message_to_thread':
            target=json.loads(row['args'])
            before=await native('read_thread',{'threadId':target['threadId'],'hostId':target.get('hostId','local'),'turnLimit':1,'itemLimit':1,'maxOutputCharsPerItem':0})
            baseline=(before.get('turns') or [{}])[0].get('id')
            baseline_status=before.get('thread',{}).get('status',{})
            baseline_was_active=(baseline_status.get('type') if isinstance(baseline_status,dict) else baseline_status)=='active'
        result = await native(row['tool'],json.loads(row['args']))
        if row['tool']=='send_message_to_thread':
            result['_bridge']={'baseline_turn_id':baseline,'baseline_was_active':baseline_was_active}
        DB.execute("UPDATE operations SET status='accepted',result=? WHERE id=?",
                   (json.dumps(result,ensure_ascii=False),operation_id))
    except (TimeoutError,ConnectionError,asyncio.IncompleteReadError,OSError) as exc:
        # A lost acknowledgement must not cause automatic duplicate delivery.
        DB.execute("UPDATE operations SET status='unknown_after_transport_error',error=? WHERE id=?",(str(exc),operation_id))
    except Exception as exc:
        DB.execute("UPDATE operations SET status='failed',error=? WHERE id=?",(str(exc),operation_id))
    DB.commit()


def submit(tool, arguments, request_id=None):
    args_json = json.dumps(arguments,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    fingerprint = hashlib.sha256((tool+'\n'+args_json).encode()).hexdigest()
    if request_id:
        existing = DB.execute('SELECT * FROM operations WHERE request_id=?',(request_id,)).fetchone()
        if existing:
            if existing['fingerprint']!=fingerprint:
                raise ValueError('client_request_id already belongs to a different request')
            return {'operationId':existing['id'],'status':existing['status'],'deduplicated':True,'backend':'desktop'}
    operation_id = str(uuid.uuid4())
    try:
        DB.execute('INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?)',
                   (operation_id,request_id,fingerprint,tool,args_json,'queued',None,None,now()))
    except sqlite3.IntegrityError:
        DB.rollback()
        existing = DB.execute('SELECT * FROM operations WHERE request_id=?',(request_id,)).fetchone()
        if not existing or existing['fingerprint'] != fingerprint:
            raise ValueError('client_request_id already belongs to a different request')
        return {'operationId':existing['id'],'status':existing['status'],'deduplicated':True,'backend':'desktop'}
    DB.commit()
    spawn(dispatch(operation_id))
    return {'operationId':operation_id,'status':'queued','deduplicated':False,'backend':'desktop'}


async def operation_status(operation_id):
    row = DB.execute('SELECT * FROM operations WHERE id=?',(operation_id,)).fetchone()
    if not row:
        raise ValueError('Unknown desktop operationId')
    data = {'operationId':row['id'],'status':row['status'],'tool':row['tool'],'createdAt':row['created_at'],'backend':'desktop'}
    if row['error']:
        data['error']=row['error']
    if row['result']:
        data['dispatchResult']=json.loads(row['result'])
    if row['status']=='accepted' and row['tool']=='send_message_to_thread':
        args=json.loads(row['args'])
        snapshot=await native('read_thread',{'threadId':args['threadId'],'hostId':args.get('hostId','local'),'turnLimit':1,'itemLimit':16,'maxOutputCharsPerItem':6000})
        data['chat']=snapshot
        latest=(snapshot.get('turns') or [{}])[0]
        baseline=data['dispatchResult'].get('_bridge',{}).get('baseline_turn_id')
        appended_to_active=data['dispatchResult'].get('_bridge',{}).get('baseline_was_active',False)
        if '_bridge' in data['dispatchResult'] and latest.get('id') and (latest['id']!=baseline or appended_to_active):
            state=latest.get('status')
            data['status']=state if state in ('completed','failed','interrupted') else 'running'
        else:
            data['status']='accepted'
        data['completionEvidence']='new desktop turn, or the active turn receiving the append; accepted alone is not completion'
    return data


def tooldef(name, description, properties=None, required=None):
    return types.Tool(name=name,description=description,inputSchema={'type':'object','properties':properties or {},'required':required or []})


ALIASES = [
    tooldef('codex_health_summary','Check the real desktop tool pipe. No historical file scan.'),
    tooldef('codex_list_projects','List the projects managed by Codex desktop, without a bridge directory restriction.'),
    tooldef('codex_list_active_chats','List running chats from the desktop catalog. Supports pagination.',{'cursor':{'type':'string'}}),
    tooldef('codex_list_project_chats','List desktop chats, optionally filtered by project. Supports pagination.',{'project_id':{'type':'string'},'cursor':{'type':'string'}}),
    tooldef('codex_search_chats','Search desktop chat titles and summaries, not rollout files. Continue with next_cursor.',{'query':{'type':'string'},'cursor':{'type':'string'}},['query']),
    tooldef('codex_get_chat','Read an existing desktop chat and its recent turns.',{'chat_id':{'type':'string'},'thread_id':{'type':'string'},'host_id':{'type':'string'},'cursor':{'type':'string'}}),
    tooldef('codex_get_chat_status','Read the actual desktop chat status.',{'chat_id':{'type':'string'},'thread_id':{'type':'string'},'host_id':{'type':'string'}}),
    tooldef('codex_submit_task','Submit to the real desktop. send_message follows up an existing chat; start_chat creates a desktop chat. Preserves existing model/settings unless explicitly supplied. Returns operationId immediately; poll codex_get_operation_status.',{'operation_type':{'type':'string','enum':['send_message','start_chat']},'chat_id':{'type':'string'},'thread_id':{'type':'string'},'host_id':{'type':'string'},'project_id':{'type':'string'},'message':{'type':'string'},'client_request_id':{'type':'string'},'model':{'type':'string'},'effort':{'type':'string'}},['operation_type','message','client_request_id']),
    tooldef('codex_get_operation_status','Read a durable desktop dispatch record and the target chat current result.',{'operation_id':{'type':'string'}},['operation_id']),
    tooldef('codex_get_runtime_capabilities','Describe the desktop backend, supported native tools and limitations.'),
]


async def alias_call(name,args):
    if name=='codex_health_summary':
        listing=await pipe_request('tools/list',{'threadStartKind':'all'})
        return {'ok':True,'overallStatus':'healthy','backend':'desktop','nativeToolCount':len(listing['tools']),'independentAppServer':False,'historyFileScan':False}
    if name=='codex_list_projects':
        return await native('list_projects',{})
    if name=='codex_search_chats':
        terms=args['query'].casefold().split()
        def matches(value):
            text=' '.join(str(value.get(k) or '') for k in ('title','summary','cwd')).casefold()
            return all(term in text for term in terms)
        params={'mode':'history','source':'codex','hostId':args.get('host_id','local'),'limit':50}
        if args.get('cursor'):
            params['cursor']=args['cursor']
        page,sidebar=await asyncio.gather(native('list_threads',params),native('list_threads',{'mode':'recent','limit':50}))
        found={t['id']:t for t in page.get('threads',[])+sidebar.get('threads',[])+sidebar.get('pinnedThreads',[]) if t.get('kind')=='codex' and matches(t)}
        # Sidebar-managed chats can be absent from the native history listing.
        # Resolve matching section references through read_thread, never files.
        references={}
        for section in sidebar.get('sections',[]):
            if all(term in section.get('name','').casefold() for term in terms):
                for key in section.get('itemKeys',[]):
                    parts=key.split(':',3)
                    if len(parts)==4 and parts[:2]==['codex','thread']:
                        references[(parts[2],parts[3])]=section['name']
        gate=asyncio.Semaphore(6)
        async def resolve(host_id,thread_id,section_name):
            async with gate:
                value=await native('read_thread',{'hostId':host_id,'threadId':thread_id,'includeTurns':False})
                thread=value.get('thread',{})
                if thread.get('id'):
                    thread['matched_section']=section_name
                    found[thread['id']]=thread
        resolved=await asyncio.gather(*(resolve(h,t,s) for (h,t),s in references.items()),return_exceptions=True)
        unresolved=sum(isinstance(value,Exception) for value in resolved)
        searched_pages=1
        deadline=time.monotonic()+15
        while not found and page.get('nextCursor') and time.monotonic()<deadline:
            params['cursor']=page['nextCursor']
            page=await native('list_threads',params)
            searched_pages+=1
            found.update({t['id']:t for t in page.get('threads',[]) if matches(t)})
        return {'ok':True,'backend':'desktop','results':list(found.values()),'returned_count':len(found),'next_cursor':page.get('nextCursor'),'searched_pages':searched_pages,'unresolved_sidebar_references':unresolved,'search_scope':'native desktop titles/summaries/cwd and matching sidebar sections; follow next_cursor; no transcript file scan'}
    if name in ('codex_list_active_chats','codex_list_project_chats','codex_search_chats'):
        params={'mode':'history','source':'codex','hostId':args.get('host_id','local'),'limit':50}
        if args.get('cursor'):
            params['cursor']=args['cursor']
        page=await native('list_threads',params)
        chats=page.get('threads',[])
        searched_pages=1
        if name=='codex_search_chats':
            terms=args['query'].casefold().split()
            def matches(chat):
                text=' '.join(str(chat.get(k) or '') for k in ('title','summary','cwd')).casefold()
                return all(q in text for q in terms)
            chats=[t for t in chats if matches(t)]
            deadline=time.monotonic()+20
            while not chats and page.get('nextCursor') and time.monotonic()<deadline:
                params['cursor']=page['nextCursor']
                page=await native('list_threads',params)
                searched_pages+=1
                chats=[t for t in page.get('threads',[]) if matches(t)]
        if name=='codex_list_active_chats':
            chats=[t for t in chats if (t.get('status',{}).get('type') if isinstance(t.get('status'),dict) else t.get('status')) in ('active','running','waiting_for_approval','waiting_for_input')]
        elif name=='codex_list_project_chats' and args.get('project_id'):
            chats=[t for t in chats if t.get('projectId')==args['project_id']]
        elif name=='codex_search_chats':
            terms=args['query'].casefold().split()
            chats=[t for t in chats if all(q in (' '.join(str(t.get(k) or '') for k in ('title','summary','cwd'))).casefold() for q in terms)]
        return {'backend':'desktop','chats':chats,'active_chats':chats if name=='codex_list_active_chats' else None,'results':chats,'returned_count':len(chats),'next_cursor':page.get('nextCursor'),'searched_pages':searched_pages,'search_scope':'desktop titles/summaries; follow next_cursor for remaining pages'}
    if name in ('codex_get_chat','codex_get_chat_status'):
        thread_id=args.get('chat_id') or args.get('thread_id')
        if not thread_id:
            raise ValueError('chat_id or thread_id is required')
        params={'threadId':thread_id,'hostId':args.get('host_id','local'),'includeTurns':name=='codex_get_chat'}
        if args.get('cursor'):
            params['cursor']=args['cursor']
        return await native('read_thread',params)
    if name=='codex_submit_task':
        if args['operation_type']=='send_message':
            target=args.get('chat_id') or args.get('thread_id')
            if not target:
                raise ValueError('chat_id or thread_id is required')
            params={'threadId':target,'hostId':args.get('host_id','local'),'prompt':args['message']}
            tool='send_message_to_thread'
        else:
            if not args.get('project_id'):
                raise ValueError('Use a desktop project_id from codex_list_projects')
            params={'prompt':args['message'],'target':{'type':'project','projectId':args['project_id'],'environment':{'type':'local'}}}
            tool='create_thread'
        if args.get('model'):
            params['model']=args['model']
        if args.get('effort'):
            params['thinking']=args['effort']
        return submit(tool,params,args.get('client_request_id'))
    if name=='codex_get_operation_status':
        return await operation_status(args['operation_id'])
    if name=='codex_get_runtime_capabilities':
        return {'backend':'desktop','nativeTools':list(CATALOG),'independentAppServer':False,'projectAllowlist':None,'historyFileScan':False,'modelPolicy':'inherit desktop chat settings','delivery':'native desktop tool semantics; accepted dispatch is not task completion','unsupported':'No invented interrupt, approval, or steer endpoint. Only tools actually offered by desktop are forwarded.'}
    raise ValueError(f'Unknown tool {name}')


def recover_operations():
    """Recover a single bridge instance without resending uncertain dispatches."""
    DB.execute("UPDATE operations SET status='unknown_after_bridge_exit' WHERE status='dispatching'")
    DB.commit()
    return [row['id'] for row in DB.execute("SELECT id FROM operations WHERE status='queued'").fetchall()]


async def main():
    pending = recover_operations()
    listing=await pipe_request('tools/list',{'threadStartKind':'all'})
    CATALOG.update({t['name']:t for t in listing['tools']})
    server=Server('codex-desktop-mcp',version='1.0.1',instructions='Control the running Codex desktop and its existing chats. No independent task worker or history file scans. Use native list_threads/read_thread. Writes return a durable operationId; poll codex_get_operation_status. Follow desktop tool descriptions and user authorization. Do not override models unless requested.')

    @server.list_tools()
    async def list_tools():
        tools=[]
        for item in CATALOG.values():
            value={k:v for k,v in item.items() if k!='namespace'}
            value=json.loads(json.dumps(value))
            value['inputSchema']=portable_schema(value['inputSchema'])
            if is_read(item['name']):
                value.setdefault('annotations',{}).setdefault('readOnlyHint',True)
                value['annotations'].setdefault('destructiveHint',False)
            if not is_read(item['name']):
                value.pop('outputSchema', None)  # The bridge returns an operation receipt.
                value['inputSchema'].setdefault('properties',{})['client_request_id']={'type':'string','description':'Stable request id for retry deduplication.'}
                value['description']+=' This bridge dispatches asynchronously; poll codex_get_operation_status with operationId.'
            tools.append(types.Tool.model_validate(value))
        aliases=[]
        for original in ALIASES:
            alias=original.model_copy(deep=True)
            if alias.name!='codex_submit_task':
                alias.annotations=types.ToolAnnotations(readOnlyHint=True,destructiveHint=False)
            aliases.append(alias)
        return tools+aliases

    @server.call_tool()
    async def call_tool(name,arguments):
        args=dict(arguments or {})
        try:
            if name in CATALOG:
                request_id=args.pop('client_request_id',None)
                Draft202012Validator(CATALOG[name]['inputSchema']).validate(args)
                result=await native(name,args) if is_read(name) else submit(name,args,request_id)
            else:
                result=await alias_call(name,args)
            if isinstance(result,dict):
                result.setdefault('ok',True)
            return [types.TextContent(type='text',text=json.dumps(result,ensure_ascii=False))]
        except Exception as exc:
            return types.CallToolResult(isError=True,content=[types.TextContent(type='text',text=json.dumps({'ok':False,'backend':'desktop','error':str(exc)},ensure_ascii=False))])

    for operation_id in pending:
        spawn(dispatch(operation_id))
    async with stdio_server() as (read,write):
        await server.run(read,write,server.create_initialization_options())


if __name__=='__main__':
    asyncio.run(main())
