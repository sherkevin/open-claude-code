import { describe, expect, it } from 'vitest';
import { workspaceEntry } from './workspaceEntry';
import type { Assistant, User } from './types';

const user: User = {id:'member',role:'member',username:'member',display_name:'Member',enabled:true,default_assistant_id:'primary'};
const primary: Assistant = {id:'primary',name:'业务助手',enabled:true,scope:'private',owner_id:user.id,
  connections:[],description:'',instructions:'',revision:1,access:{all_members:false,user_ids:[]}};
const legacy = {...primary,id:'legacy',name:'Internal R2'};
const team = {...primary,id:'team',name:'共享助手',scope:'team' as const};
const list = [legacy,team,primary];
const entry = {member:'e31ab643c44f7a0ec824b59d1194d60dac334200d845e61d2d289daa0f087ea4',assistant:'986a1b7135f4986150aa5fa0028feeaa66cdaf3ed6a00a355dd86e042f7fb494',historyNames:{'c49fea7425fa7f8699897a97c159c6690267d9003bb78c53fafa8fc15c325d84':'历史查询助手'}};

describe('curated workspace',()=>{
  it('pins the published assistant and preserves all original IDs for history',async()=>{
    const {assistants,pinnedId} = await workspaceEntry(user,list,entry);
    expect(pinnedId).toBe(primary.id);
    expect(assistants.map(a=>a.id)).toEqual(list.map(a=>a.id));
    expect(assistants[0].name).toBe('历史查询助手');
    expect(legacy.name).toBe('Internal R2');
  });
  it('does not change other members or administrators',async()=>{
    for(const other of [{...user,id:'different'},{...user,role:'admin' as const}]) {
      const result=await workspaceEntry(other,list,entry);
      expect(result.pinnedId).toBeUndefined();
      expect(result.assistants).toBe(list);
    }
  });
  it('never falls back when the published resource is unavailable or its scope changes',async()=>{
    for(const rows of [[team,legacy],[team,{...primary,enabled:false}],[{...primary,scope:'team' as const}],[{...primary,owner_id:'different'}]]) {
      expect((await workspaceEntry(user,rows,entry)).pinnedId).toBe('');
    }
  });
});
