import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import type { Task, TaskDetail, User } from "../api/types";
import {
  CorrespondenceForm,
  CorrespondenceList,
  linksOf,
  PromiseForm,
  PromiseTable,
} from "../components/followup";
import { AssigneeSelect, NewTaskForm, Options, PRIORITIES, SendForm } from "../components/forms";
import { TaskTable } from "../components/tables";
import { Badge, ErrorText, Facts, Field, Loaded, Page, Panel, RecordLink } from "../components/ui";
import { formatDate, formatDateTime, plural } from "../lib/format";
import { useApi, useSend } from "../lib/workspace";

export function TasksPage() {
  const [state, setState] = useState("active");
  const [assignee, setAssignee] = useState("");
  const [adding, setAdding] = useState(false);
  const users = useApi<User[]>("/users");
  const query = useApi<Task[]>("/tasks", {
    active_only: state === "active",
    status: state === "active" || state === "all" ? "" : state,
    assignee_id: assignee,
  });
  return (
    <Page
      title="Tasks"
      actions={
        <button type="button" aria-expanded={adding} onClick={() => setAdding((on) => !on)}>
          {adding ? "Close" : "New task"}
        </button>
      }
    >
      {adding && (
        <Panel title="New task">
          <NewTaskForm onDone={() => setAdding(false)} />
        </Panel>
      )}
      <Panel title="Follow-up work" flush aside={query.data && plural(query.data.length, "task")}>
        <div className="panel-body filters">
          <Field label="Status">
            <select value={state} onChange={(e) => setState(e.target.value)}>
              <Options
                values={["active", "open", "in_progress", "waiting", "resolved", "all"]}
                names={{ active: "Not resolved" }}
              />
            </select>
          </Field>
          <Field label="Assigned to">
            <select value={assignee} onChange={(e) => setAssignee(e.target.value)}>
              <option value="">Anyone</option>
              {users.data?.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.name}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Loaded query={query}>
          {(tasks) => <TaskTable rows={tasks} empty="No tasks match." />}
        </Loaded>
      </Panel>
    </Page>
  );
}

export function TaskPage() {
  const { id } = useParams();
  const query = useApi<TaskDetail>(`/tasks/${id}`);
  return <Loaded query={query}>{(task) => <TaskView task={task} />}</Loaded>;
}

function TaskView(props: { task: TaskDetail }) {
  const { task } = props;
  const links = linksOf(task);
  const [form, setForm] = useState<"promise" | "contact" | null>(null);
  const toggle = (name: "promise" | "contact", text: string) =>
    links && (
      <button
        type="button"
        aria-expanded={form === name}
        onClick={() => setForm(form === name ? null : name)}
      >
        {form === name ? "Close" : text}
      </button>
    );
  return (
    <Page
      title={task.title}
      subtitle={`Created by ${task.created_by} on ${formatDateTime(task.created_at)}`}
    >
      <div className="columns">
        <div className="stack">
          <Panel title="Task">
            {task.description && <p className="prose">{task.description}</p>}
            <Facts
              items={[
                ["Status", <Badge key="s" value={task.status} />],
                ["Customer", <RecordLink key="c" record={task.customer} />],
                ["Invoice", <RecordLink key="i" record={task.invoice} />],
                [
                  "Exception",
                  task.exception_id ? (
                    <Link key="e" to={`/exceptions/${task.exception_id}`}>
                      Exception {task.exception_id}
                    </Link>
                  ) : (
                    "—"
                  ),
                ],
                ["Due", formatDate(task.due_on)],
                ["Assigned to", task.assignee ?? "Nobody"],
              ]}
            />
          </Panel>
          {task.status === "resolved" ? <Resolved task={task} /> : <Editor task={task} />}
        </div>
        <div className="stack">
          <Panel title="Notes">
            {task.notes.length === 0 && <p className="muted">No notes yet.</p>}
            <ul className="log">
              {task.notes.map((note) => (
                <li key={note.id}>
                  <p className="prose">{note.body}</p>
                  <span className="muted">
                    {note.author}, {formatDateTime(note.created_at)}
                  </span>
                </li>
              ))}
            </ul>
            <SendForm submit="Add note" path={`/tasks/${task.id}/notes`} toBody={(v) => v}>
              <Field label="New note" wide>
                <textarea name="body" required maxLength={10000} />
              </Field>
            </SendForm>
          </Panel>
          <Panel title="Promises to pay" flush aside={toggle("promise", "Record a promise")}>
            {form === "promise" && links && (
              <div className="panel-body">
                <PromiseForm links={links} />
              </div>
            )}
            <PromiseTable items={task.promises} />
          </Panel>
          <Panel title="Correspondence" flush aside={toggle("contact", "Record contact")}>
            {form === "contact" && links && (
              <div className="panel-body">
                <CorrespondenceForm links={links} />
              </div>
            )}
            <CorrespondenceList items={task.correspondence} />
          </Panel>
          {!links && (
            <p className="muted">
              Promises and correspondence belong to a customer, and this task has none.
            </p>
          )}
        </div>
      </div>
    </Page>
  );
}

function Editor(props: { task: TaskDetail }) {
  const { task } = props;
  return (
    <>
      <Panel title="Change">
        <SendForm
          key={task.updated_at}
          submit="Save changes"
          method="PATCH"
          keepValues
          path={`/tasks/${task.id}`}
          toBody={(values) => ({
            ...values,
            assignee_id: values.assignee_id ? Number(values.assignee_id) : null,
          })}
        >
          <Field label="Status">
            <select name="status" defaultValue={task.status}>
              <Options values={["open", "in_progress", "waiting"]} />
            </select>
          </Field>
          <Field label="Priority">
            <select name="priority" defaultValue={task.priority}>
              <Options values={PRIORITIES} />
            </select>
          </Field>
          <Field label="Assign to">
            <AssigneeSelect value={task.assignee_id} />
          </Field>
          <Field label="Due date">
            <input name="due_on" type="date" defaultValue={task.due_on ?? ""} />
          </Field>
        </SendForm>
      </Panel>
      <Panel title="Resolve">
        <SendForm submit="Resolve task" path={`/tasks/${task.id}/resolve`} toBody={(v) => v}>
          <Field label="How was it resolved?" wide>
            <textarea name="resolution" required maxLength={10000} />
          </Field>
        </SendForm>
      </Panel>
    </>
  );
}

function Resolved(props: { task: TaskDetail }) {
  const { task } = props;
  const send = useSend();
  return (
    <Panel title="Resolution">
      <p className="prose">{task.resolution}</p>
      <p className="muted">
        {task.resolved_by}, {formatDateTime(task.resolved_at)}
      </p>
      <ErrorText error={send.error} />
      <div className="actions">
        <button
          type="button"
          disabled={send.isPending}
          onClick={() => send.mutate({ path: `/tasks/${task.id}/reopen` })}
        >
          Reopen
        </button>
      </div>
    </Panel>
  );
}
