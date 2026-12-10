// What the viewer asks of a store, and the shapes of the answers. The shapes are generated from the service's
// description (`npm run types`), which comes from pyrsistable.explorer_model.
import type { components } from "./schema";

type Shapes = components["schemas"];
export type AsOf = Shapes["AsOf"];
export type Kind = Shapes["Kind"];
export type ValueType = Shapes["ValueType"];
export type Column = Shapes["Column"];
export type TypeSummary = Shapes["TypeSummary"];
export type TypeSchema = Shapes["TypeSchema"];
export type Op = Shapes["Op"];
export type Filter = Shapes["Filter"];
export type Sort = Shapes["Sort"];
export type Version = Shapes["Version"];
export type Page = Shapes["Page"];
export type StoredObject = Shapes["StoredObject"];
export type Change = Shapes["Change"];
export type TimelineEvent = Shapes["TimelineEvent"];
export type Timeline = Shapes["Timeline"];
export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
export type Values = { [column: string]: Json };
/** One object as a row, with its values typed as JSON */
export type Row = Omit<Shapes["Row"], "values"> & { values: Values };
/** A query, of which any part may be left out */
export type Query = Partial<Shapes["Query"]>;

export const LATEST: AsOf = { effective_time: null, entry_time: null };

/**
 * Everything the viewer asks of a store. The viewer only ever talks to one of these, so it does not care whether
 * the answers come over HTTP (HttpExplorer) or, hosted inside a Python application, from a direct call.
 */
export interface Explorer {
  types(): Promise<TypeSummary[]>;
  schema(typeName: string): Promise<TypeSchema>;
  objects(typeName: string, query?: Query): Promise<Page>;
  read(objectId: string, asOf?: AsOf): Promise<StoredObject>;
  history(objectId: string): Promise<Change[]>;
  timeline(objectId: string, of: string, asOf?: AsOf): Promise<Timeline>;
}

/** An Explorer that asks pyrsistable's web service */
export class HttpExplorer implements Explorer {
  constructor(private readonly base = "/api") {}

  private async request<T>(path: string, params: Record<string, string | null | undefined> = {}, body?: unknown) {
    const given = Object.entries(params).filter((entry): entry is [string, string] => !!entry[1]);
    const search = given.length ? `?${new URLSearchParams(given)}` : "";
    const response = await fetch(`${this.base}${path}${search}`, {
      method: body === undefined ? "GET" : "POST",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) {
      const detail = await response.json().then((error) => error.detail, () => null);
      throw new Error(typeof detail === "string" ? detail : `${response.status} ${response.statusText}`);
    }
    return (await response.json()) as T;
  }

  types() {
    return this.request<TypeSummary[]>("/types");
  }

  schema(typeName: string) {
    return this.request<TypeSchema>(`/types/${encodeURIComponent(typeName)}`);
  }

  objects(typeName: string, query: Query = {}) {
    return this.request<Page>(`/types/${encodeURIComponent(typeName)}/objects`, {}, query);
  }

  read(objectId: string, asOf: AsOf = LATEST) {
    return this.request<StoredObject>("/object", { id: objectId, ...asOf });
  }

  history(objectId: string) {
    return this.request<Change[]>("/object/history", { id: objectId });
  }

  timeline(objectId: string, of: string, asOf: AsOf = LATEST) {
    return this.request<Timeline>("/object/timeline", { id: objectId, of, ...asOf });
  }
}

/** The name of the type an object is of, which is the part of its id before the last "/" */
export const typeOf = (objectId: string) => objectId.slice(0, objectId.lastIndexOf("/"));
