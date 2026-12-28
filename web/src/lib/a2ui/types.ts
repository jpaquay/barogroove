export interface A2uiComponentDef {
  id: string;
  component: string;
  [key: string]: unknown;
}

export interface A2uiEnvelope {
  createSurface?: {
    surfaceId: string;
    catalogId?: string;
    surfaceProperties?: Record<string, unknown>;
    components?: A2uiComponentDef[];
    dataModel?: Record<string, unknown>;
  };
  updateComponents?: {
    surfaceId: string;
    components: A2uiComponentDef[];
  };
  updateDataModel?: {
    surfaceId: string;
    path?: string;
    value?: unknown;
    contents?: unknown;
  };
}

export function resolveA2uiValue(
  raw: unknown,
  dataModel: Record<string, unknown>,
  itemScope?: Record<string, unknown>
): unknown {
  if (raw === null || raw === undefined) return raw;
  if (typeof raw !== 'object') return raw;
  if (Array.isArray(raw)) {
    return raw.map((el) => resolveA2uiValue(el, dataModel, itemScope));
  }
  const obj = raw as Record<string, unknown>;
  if (typeof obj.path === 'string') {
    const path = obj.path;
    if (itemScope && !path.startsWith('/')) {
      return lookupPath(itemScope, path);
    }
    return lookupPath(dataModel, path);
  }
  if ('literalString' in obj) return obj.literalString;
  if ('literalNumber' in obj) return obj.literalNumber;
  if ('literalBoolean' in obj) return obj.literalBoolean;
  if ('literalArray' in obj) return obj.literalArray;
  return raw;
}

const FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function lookupPath(root: Record<string, unknown>, path: string): unknown {
  const clean = path.replace(/^\/+/, '');
  if (!clean) return root;
  const parts = clean.split('/');
  let cur: unknown = root;
  for (const part of parts) {
    if (FORBIDDEN_KEYS.has(part)) return undefined;
    if (cur && typeof cur === 'object' && !Array.isArray(cur) && Object.hasOwn(cur, part)) {
      cur = (cur as Record<string, unknown>)[part];
    } else {
      return undefined;
    }
  }
  return cur;
}

export function parseA2uiEnvelopes(envelopes: A2uiEnvelope[]): {
  surfaceId: string;
  rootId: string;
  components: Map<string, A2uiComponentDef>;
  dataModel: Record<string, unknown>;
} {
  let surfaceId = 'surface';
  const components = new Map<string, A2uiComponentDef>();
  let dataModel: Record<string, unknown> = {};
  let rootId = 'root';

  for (const env of envelopes) {
    if (env.createSurface?.surfaceId) {
      surfaceId = env.createSurface.surfaceId;
    }
    if (env.createSurface?.components) {
      for (const comp of env.createSurface.components) {
        if (comp && comp.id) {
          components.set(comp.id, comp);
          if (comp.id === 'root') rootId = 'root';
        }
      }
      if (!components.has(rootId) && env.createSurface.components.length > 0) {
        rootId = env.createSurface.components[0].id;
      }
    }
    if (
      env.createSurface?.dataModel &&
      typeof env.createSurface.dataModel === 'object' &&
      !Array.isArray(env.createSurface.dataModel)
    ) {
      dataModel = { ...dataModel, ...env.createSurface.dataModel };
    }
    if (env.updateComponents?.components) {
      for (const comp of env.updateComponents.components) {
        if (comp && comp.id) {
          components.set(comp.id, comp);
          if (comp.id === 'root') rootId = 'root';
        }
      }
      if (!components.has(rootId) && env.updateComponents.components.length > 0) {
        rootId = env.updateComponents.components[0].id;
      }
    }
    if (env.updateDataModel) {
      const p = (env.updateDataModel.path ?? '/').replace(/^\/+/, '');
      const val =
        env.updateDataModel.value !== undefined
          ? env.updateDataModel.value
          : env.updateDataModel.contents;
      if (!p) {
        if (val && typeof val === 'object' && !Array.isArray(val)) {
          dataModel = { ...dataModel, ...(val as Record<string, unknown>) };
        }
      } else {
        const parts = p.split('/');
        if (parts.some((seg) => !seg || FORBIDDEN_KEYS.has(seg))) {
          continue;
        }
        let cursor: Record<string, unknown> = dataModel;
        for (let i = 0; i < parts.length - 1; i += 1) {
          const seg = parts[i];
          if (!Object.hasOwn(cursor, seg) || !cursor[seg] || typeof cursor[seg] !== 'object') {
            cursor[seg] = {};
          }
          cursor = cursor[seg] as Record<string, unknown>;
        }
        cursor[parts[parts.length - 1]] = val;
      }
    }
  }

  return { surfaceId, rootId, components, dataModel };
}
