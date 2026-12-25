import { type FormEvent, type ReactNode, useState } from "react";
import type { Task, User } from "../api/types";
import { useApi, useSend } from "../lib/workspace";
import { ErrorText, Field } from "./ui";

/** Reads a form's fields as trimmed text. Blank ones come back as null, never as "". */
export function readForm(form: HTMLFormElement): Record<string, string | null> {
  const values: Record<string, string | null> = {};
  for (const [name, value] of new FormData(form)) {
    values[name] = typeof value === "string" && value.trim() ? value.trim() : null;
  }
  return values;
}

/** A form that sends one request, reports a refusal, and clears itself when it worked. */
export function SendForm<T>(props: {
  submit: string;
  path: string;
  method?: "POST" | "PATCH";
  toBody: (values: Record<string, string | null>) => unknown;
  onDone?: (result: T) => void;
  children: ReactNode;
  keepValues?: boolean;
  extra?: ReactNode;
}) {
  const [round, setRound] = useState(0);
  const send = useSend<T>((result) => {
    if (!props.keepValues) setRound((n) => n + 1);
    props.onDone?.(result);
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (send.isPending) return;
    send.mutate({
      method: props.method,
      path: props.path,
      body: props.toBody(readForm(event.currentTarget)),
    });
  };
  return (
    <form key={round} className="form" onSubmit={submit}>
      {props.children}
      <ErrorText error={send.error} />
      <div className="actions">
        <button type="submit" className="primary" disabled={send.isPending}>
          {send.isPending ? "Saving…" : props.submit}
        </button>
        {props.extra}
      </div>
    </form>
  );
}

export function AssigneeSelect(props: { value?: number | null }) {
  const users = useApi<User[]>("/users");
  return (
    // The key makes the saved value show once the list of users has loaded.
    <select name="assignee_id" key={users.data?.length} defaultValue={props.value ?? ""}>
      <option value="">Nobody yet</option>
      {users.data?.map((user) => (
        <option key={user.id} value={user.id}>
          {user.name} ({user.role})
        </option>
      ))}
    </select>
  );
}

export function Options(props: { values: string[]; names?: Record<string, string> }) {
  return props.values.map((value) => (
    <option key={value} value={value}>
      {props.names?.[value] ?? value.charAt(0).toUpperCase() + value.slice(1).replaceAll("_", " ")}
    </option>
  ));
}

export const PRIORITIES = ["low", "normal", "high", "urgent"];

export function NewTaskForm(props: {
  title?: string;
  priority?: string;
  links?: { customer_id?: number | null; invoice_id?: number; exception_id?: number };
  onDone?: (task: Task) => void;
}) {
  return (
    <SendForm<Task>
      submit="Create task"
      path="/tasks"
      onDone={props.onDone}
      toBody={(values) => ({
        ...props.links,
        ...values,
        assignee_id: values.assignee_id ? Number(values.assignee_id) : null,
      })}
    >
      <Field label="What needs doing" wide>
        <input name="title" required maxLength={300} defaultValue={props.title} />
      </Field>
      <Field label="Assign to">
        <AssigneeSelect />
      </Field>
      <Field label="Priority">
        <select name="priority" defaultValue={props.priority ?? "normal"}>
          <Options values={PRIORITIES} />
        </select>
      </Field>
      <Field label="Due date">
        <input name="due_on" type="date" />
      </Field>
      <Field label="Details" wide>
        <textarea name="description" maxLength={10000} />
      </Field>
    </SendForm>
  );
}
