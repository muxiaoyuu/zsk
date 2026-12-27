import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiClient, requestMessage, type AccessPreview, type AccessSnapshot, type AccessTag, type DepartmentNode,
  type TagRule, type TaggedDocument,
} from "./api";

type Commit = (operation: (signal: AbortSignal) => Promise<unknown>, message: string) => void;

function departmentPath(id: string, departments: DepartmentNode[]): string {
  const row = departments.find((item) => item.id === id);
  if (!row) return id;
  return row.parent_id ? `${departmentPath(row.parent_id, departments)} / ${row.name}` : row.name;
}

function belongsTo(id: string, root: string, departments: DepartmentNode[]): boolean {
  if (id === root) return true;
  const parent = departments.find((row) => row.id === id)?.parent_id;
  return !!parent && belongsTo(parent, root, departments);
}

function DepartmentOptions({ departments, all = departments }: { departments: DepartmentNode[]; all?: DepartmentNode[] }) {
  return <>{departments.map((item) =>
    <option value={item.id} key={item.id}>{departmentPath(item.id, all)}</option>)}</>;
}

function DepartmentsPanel({ client, data, busy, commit }: {
  client: ApiClient; data: AccessSnapshot; busy: boolean; commit: Commit;
}) {
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [parent, setParent] = useState(data.root_id);
  const [inherit, setInherit] = useState(true);
  const row = data.departments.find((item) => item.id === id);
  const root = id === data.root_id;
  const parents = data.departments.filter((item) => !id || !belongsTo(item.id, id, data.departments));

  function select(value: string) {
    const item = data.departments.find((candidate) => candidate.id === value);
    setId(value);
    setName(item?.name ?? "");
    setParent(item?.parent_id ?? data.root_id);
    setInherit(item?.inherits_parent ?? true);
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    commit(async (signal) => {
      const saved = await client.saveDepartment({
        name: name.trim(), parent_id: root ? null : parent, inherits_parent: inherit,
      }, signal, row?.id);
      if (!signal.aborted) setId(saved.id);
    }, "部门已保存。");
  }

  return <section className="panel settings-card" aria-label="部门树">
    <h2>部门树</h2>
    <form onSubmit={save}>
      <label>选择部门<select value={id} onChange={(event) => select(event.target.value)}>
        <option value="">新建子部门</option><DepartmentOptions departments={data.departments} />
      </select></label>
      <div className="settings-fields">
        <label>部门名称<input value={name} onChange={(event) => setName(event.target.value)} maxLength={128} required /></label>
        {!root && <label>上级部门<select value={parent} onChange={(event) => setParent(event.target.value)}>
          <DepartmentOptions departments={parents} all={data.departments} />
        </select></label>}
      </div>
      {!root && <label className="eval-checkbox"><input type="checkbox" checked={inherit}
        onChange={(event) => setInherit(event.target.checked)} />继承上级部门的文档与可继承标签规则</label>}
      <div className="settings-actions">
        <button type="submit" className="primary" disabled={busy || !name.trim()}>{row ? "保存部门" : "新建子部门"}</button>
        {row && !root && <button type="button" className="secondary" disabled={busy} onClick={() => {
          if (!window.confirm("删除这个空部门？")) return;
          commit(async (signal) => {
            await client.deleteAccessObject("departments", id, signal);
            if (!signal.aborted) select("");
          }, "部门已删除。");
        }}>删除空部门</button>}
      </div>
    </form>
  </section>;
}

function MembersPanel({ client, data, busy, commit }: {
  client: ApiClient; data: AccessSnapshot; busy: boolean; commit: Commit;
}) {
  const [id, setId] = useState("");
  const [department, setDepartment] = useState("");
  const [active, setActive] = useState(true);
  return <section className="panel settings-card" aria-label="成员权限">
    <h2>成员权限</h2>
    <form onSubmit={(event) => {
      event.preventDefault();
      if (id && department) commit((signal) => client.updateMember(id, department, active, signal), "成员权限已保存。");
    }}>
      <label>普通成员<select value={id} onChange={(event) => {
        const selected = data.members.find((user) => user.id === event.target.value);
        setId(selected?.id ?? "");
        setDepartment(selected?.department_id ?? "");
        setActive(selected?.active ?? true);
      }}>
        <option value="">选择普通成员</option>
        {data.members.filter((user) => !user.is_admin).map((user) =>
          <option key={user.id} value={user.id}>{user.username}{user.active ? "" : " · 已停用"}</option>)}
      </select></label>
      {id && <><label>所属部门<select value={department} onChange={(event) => setDepartment(event.target.value)}>
        <DepartmentOptions departments={data.departments} />
      </select></label>
      <label className="eval-checkbox"><input type="checkbox" checked={active}
        onChange={(event) => setActive(event.target.checked)} />允许登录</label>
      <button className="primary" type="submit" disabled={busy}>保存成员权限</button></>}
    </form>
    <p className="muted">移动或停用成员会撤销该账号已发出的登录令牌。</p>
  </section>;
}

function TagRules({ tag, data, busy, commit, client }: {
  tag: AccessTag; data: AccessSnapshot; busy: boolean; commit: Commit; client: ApiClient;
}) {
  const [rules, setRules] = useState(tag.rules);
  const [department, setDepartment] = useState(tag.department_id);
  const [effect, setEffect] = useState<TagRule["effect"]>("allow");
  const [inherit, setInherit] = useState(false);
  return <form aria-label="标签规则" onSubmit={(event) => {
    event.preventDefault();
    commit((signal) => client.saveTagRules(tag.id, rules, signal), "标签规则已生效。");
  }}>
    <h3>部门 × 标签规则</h3>
    <p className="muted">文档上的每个标签都需要允许规则，拒绝优先。未命中允许规则时，该标签限制文档可见性。</p>
    <div className="settings-fields">
      <label>规则部门<select value={department} onChange={(event) => setDepartment(event.target.value)}>
        <DepartmentOptions departments={data.departments.filter((row) => belongsTo(row.id, tag.department_id, data.departments))}
          all={data.departments} />
      </select></label>
      <label>规则动作<select value={effect} onChange={(event) => setEffect(event.target.value as TagRule["effect"])}>
        <option value="allow">允许</option><option value="deny">拒绝</option>
      </select></label>
    </div>
    <label className="eval-checkbox"><input type="checkbox" checked={inherit}
      onChange={(event) => setInherit(event.target.checked)} />规则传给可继承的子部门</label>
    <button type="button" className="secondary" disabled={busy} onClick={() => setRules((prior) =>
      [...prior.filter((rule) => rule.department_id !== department),
        { department_id: department, effect, inherit_to_children: inherit }])}>加入或替换规则</button>
    {rules.length > 0 && <ul className="settings-preview">{rules.map((rule) => <li key={rule.department_id}>
      {departmentPath(rule.department_id, data.departments)} · {rule.effect === "allow" ? "允许" : "拒绝"}
      {rule.inherit_to_children ? " · 可继承" : ""}
      <button type="button" className="secondary" disabled={busy}
        onClick={() => setRules((prior) => prior.filter((item) => item.department_id !== rule.department_id))}>移除规则</button>
    </li>)}</ul>}
    <button type="submit" className="primary" disabled={busy}>保存标签规则</button>
  </form>;
}

function TagsPanel({ client, data, busy, commit }: {
  client: ApiClient; data: AccessSnapshot; busy: boolean; commit: Commit;
}) {
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [owner, setOwner] = useState(data.root_id);
  const tag = data.tags.find((item) => item.id === id);
  return <section className="panel settings-card" aria-label="标签 ACL">
    <h2>标签 ACL</h2>
    <form onSubmit={(event) => {
      event.preventDefault();
      if (name.trim()) commit(async (signal) => {
        const saved = await client.saveAccessTag(name.trim(), owner, signal, tag?.id);
        if (!signal.aborted) setId(saved.id);
      }, "标签已保存。");
    }}>
      <label>选择标签<select value={id} onChange={(event) => {
        const current = data.tags.find((item) => item.id === event.target.value);
        setId(current?.id ?? "");
        setName(current?.name ?? "");
        setOwner(current?.department_id ?? data.root_id);
      }}>
        <option value="">新建标签</option>
        {data.tags.map((item) => <option key={item.id} value={item.id}>
          {item.name} · {departmentPath(item.department_id, data.departments)}
        </option>)}
      </select></label>
      <div className="settings-fields">
        <label>标签名称<input value={name} maxLength={64} required onChange={(event) => setName(event.target.value)} /></label>
        <label>标签部门<select value={owner} disabled={!!tag} onChange={(event) => setOwner(event.target.value)}>
          <DepartmentOptions departments={data.departments} />
        </select></label>
      </div>
      <div className="settings-actions">
        <button type="submit" className="primary" disabled={busy || !name.trim()}>{tag ? "保存标签名" : "新建标签"}</button>
        {tag && <button type="button" className="secondary" disabled={busy} onClick={() => {
          if (!window.confirm("删除这个未使用的标签？")) return;
          commit(async (signal) => {
            await client.deleteAccessObject("access-tags", tag.id, signal);
            if (!signal.aborted) { setId(""); setName(""); }
          }, "标签已删除。");
        }}>删除标签</button>}
      </div>
    </form>
    {tag && <TagRules tag={tag} data={data} client={client} busy={busy} commit={commit}
      key={`${tag.id}:${JSON.stringify(tag.rules)}`} />}
  </section>;
}

function DocumentControls({ client, data, doc, busy, commit }: {
  client: ApiClient; data: AccessSnapshot; doc: TaggedDocument; busy: boolean; commit: Commit;
}) {
  const [tags, setTags] = useState(doc.tag_ids);
  const [department, setDepartment] = useState(data.root_id);
  const [preview, setPreview] = useState<AccessPreview>();
  const ownTags = data.tags.filter((tag) => tag.department_id === doc.department_id);
  return <>
    <form onSubmit={(event) => {
      event.preventDefault();
      setPreview(undefined);
      commit((signal) => client.saveDocumentTags(doc.id, tags, signal), "文档标签已生效。");
    }}>
      {ownTags.length > 0 && <fieldset className="eval-gold"><legend>应用标签</legend>
        {ownTags.map((tag) => <label key={tag.id}>
          <input type="checkbox" checked={tags.includes(tag.id)} onChange={(event) => setTags((prior) =>
            event.target.checked ? [...prior, tag.id] : prior.filter((id) => id !== tag.id))} /> {tag.name}
        </label>)}
      </fieldset>}
      <button type="submit" className="primary" disabled={busy || !ownTags.length}>保存文档标签</button>
    </form>
    <label>预览部门<select value={department} onChange={(event) => { setDepartment(event.target.value); setPreview(undefined); }}>
      <DepartmentOptions departments={data.departments} />
    </select></label>
    <button className="secondary" type="button" disabled={busy} onClick={() => commit(async (signal) => {
      const result = await client.previewDocumentAccess(doc.id, department, signal);
      if (!signal.aborted) setPreview(result);
    }, "")}>检查有效权限</button>
    {preview && <p role="status">{[
      preview.document_visible ? "文档可见" : "文档不可见",
      preview.library_visible ? "知识库可见" : "知识库不可见",
      preview.index_ready ? "活动代已入库" : "当前不可检索",
    ].join(" · ")}</p>}
  </>;
}

export function AccessManagement({ client }: { client: ApiClient }) {
  const [data, setData] = useState<AccessSnapshot>();
  const [offset, setOffset] = useState(0);
  const [revision, setRevision] = useState(0);
  const [documentId, setDocumentId] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    client.accessSnapshot(offset, controller.signal).then((view) => {
      if (!controller.signal.aborted) setData(view);
    }).catch((failure: unknown) => { if (!controller.signal.aborted) setError(requestMessage(failure)); });
    return () => controller.abort();
  }, [client, offset, revision]);
  useEffect(() => () => pending.current?.abort(), []);

  const commit: Commit = (operation, feedback) => {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setError("");
    setMessage("");
    void operation(controller.signal).then(() => {
      if (!controller.signal.aborted && feedback) {
        setMessage(feedback);
        setRevision((value) => value + 1);
      }
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(requestMessage(failure));
    }).finally(() => {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    });
  };
  const doc = data?.documents.find((item) => item.id === documentId);
  return <div className="settings-stack">
    <h1>权限与审计</h1>
    <a href="#/admin/observability">查看审计日志和用量</a>
    {error && <p className="notice error" role="alert">{error}</p>}
    {message && <p className="notice success" role="status">{message}</p>}
    {!data && !error && <p role="status">正在读取权限配置…</p>}
    {data && <>
      <DepartmentsPanel client={client} data={data} busy={busy} commit={commit} />
      <MembersPanel client={client} data={data} busy={busy} commit={commit} />
      <TagsPanel client={client} data={data} busy={busy} commit={commit} />
      <section className="panel settings-card" aria-label="文档标签">
        <h2>文档标签与权限预览</h2>
        <label>管理文档<select value={doc?.id ?? ""} onChange={(event) => setDocumentId(event.target.value)}>
          <option value="">选择文档</option>{data.documents.map((item) =>
            <option value={item.id} key={item.id}>{item.filename} · {departmentPath(item.department_id, data.departments)}</option>)}
        </select></label>
        {doc && <DocumentControls client={client} data={data} doc={doc} commit={commit} busy={busy}
          key={`${doc.id}:${doc.tag_ids.join(",")}:${revision}`} />}
        <div className="settings-actions">
          {offset > 0 && <button type="button" className="secondary" disabled={busy}
            onClick={() => { setDocumentId(""); setOffset(Math.max(0, offset - 50)); }}>上一页文档</button>}
          {data.next_offset !== null && <button type="button" className="secondary" disabled={busy}
            onClick={() => { setDocumentId(""); setOffset(data.next_offset ?? 0); }}>下一页文档</button>}
        </div>
      </section>
    </>}
  </div>;
}
