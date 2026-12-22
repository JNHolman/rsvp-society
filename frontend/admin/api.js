import { state } from './state.js';
import { API_DEFAULT } from './constants.js';

const DEFAULT_MAX_PAGE_REQUESTS = 250;
const PAGE_TOKEN_FIELDS = ['next_page_token', 'nextPageToken', 'nextToken', 'cursor'];

export async function apiFetch(path, options = {}, config = {}) {
  const { auth = true } = config;
  const { headers = {}, body, ...rest } = options;
  const finalHeaders = { ...headers };

  if (auth && state.adminToken) {
    finalHeaders['x-admin-token'] = state.adminToken;
  }

  let finalBody = body;
  if (body !== undefined && body !== null && typeof body !== 'string' && !(body instanceof FormData)) {
    finalBody = JSON.stringify(body);
    if (!finalHeaders['content-type']) {
      finalHeaders['content-type'] = 'application/json';
    }
  }

  const url = new URL(path, API_DEFAULT);
  if (url.origin !== new URL(API_DEFAULT).origin) throw new Error("Untrusted API address");
  return fetch(url.href, {
    ...rest,
    redirect: 'error',
    headers: finalHeaders,
    body: finalBody,
  });
}

export async function apiJson(path, options = {}, config = {}) {
  const response = await apiFetch(path, options, config);
  let data;

  try {
    data = await response.json();
  } catch {
    if (!config.requireJsonContainer || !response.ok) data = {};
  }

  if (config.requireJsonContainer && response.ok && (!data || typeof data !== 'object')) {
    throw new Error(`Malformed API response (${response.status}). Expected a JSON object or array.`);
  }

  if (!response.ok || data.ok === false) {
    const error = new Error(data.error || `Request failed (${response.status})`);
    error.status = response.status;
    error.data = data;
    throw error;
  }

  return data;
}

function expectsContinuation(payload) {
  const currentPage = Number(payload?.page ?? payload?.pageNumber ?? payload?.currentPage);
  const totalPages = Number(payload?.totalPages ?? payload?.pages);
  return payload?.hasMore === true || payload?.more === true
    || Boolean(payload?.token || payload?.nextCursor || payload?.lastEvaluatedKey)
    || (Number.isFinite(currentPage) && Number.isFinite(totalPages) && currentPage < totalPages);
}

function paginationError(message, code, path, pagesFetched) {
  return Object.assign(new Error(message), { code, path, pagesFetched });
}

function resolveMaxPages(options = {}) {
  if (Number.isFinite(options.maxPages) && options.maxPages > 0) return options.maxPages;

  const configured = Number.parseInt(localStorage.getItem('rsvp_max_page_requests') || '', 10);
  if (Number.isFinite(configured) && configured > 0) return configured;

  return DEFAULT_MAX_PAGE_REQUESTS;
}

export async function fetchAllPages(basePath, itemExtractor, options = {}) {
  const maxPages = resolveMaxPages(options);
  const url = new URL(basePath, API_DEFAULT);
  const requestConfig = { ...options.requestConfig, requireJsonContainer: true };
  const pages = [];
  const items = [];
  const initialToken = url.searchParams.get('nextPageToken')
    || PAGE_TOKEN_FIELDS.map((field) => url.searchParams.get(field)).find(Boolean);
  const seenTokens = new Set(initialToken ? [initialToken.trim()] : []);

  while (true) {
    const payload = await apiJson(url.href, options.requestOptions || {}, requestConfig);
    pages.push(payload);

    const pageItems = itemExtractor(payload);
    if (!Array.isArray(pageItems)) {
      throw paginationError(`Incomplete results for ${basePath}. Expected an array of items.`,
        'PAGINATION_INCOMPLETE', basePath, pages.length);
    }
    for (const item of pageItems) items.push(item);

    const field = PAGE_TOKEN_FIELDS.find((name) => payload?.[name]);
    if (!field && !expectsContinuation(payload)) break;

    const value = field ? payload[field] : null;
    const token = typeof value === 'string' ? value.trim() : '';
    if (!token) {
      throw paginationError(`Incomplete results for ${basePath}. The API did not provide a usable continuation token.`,
        'PAGINATION_INCOMPLETE', basePath, pages.length);
    }
    if (seenTokens.has(token)) {
      throw paginationError(`Incomplete results for ${basePath}. The API repeated a continuation token.`,
        'PAGINATION_TOKEN_REPEATED', basePath, pages.length);
    }
    if (pages.length >= maxPages) {
      throw paginationError(`Pagination limit reached for ${basePath}. Increase rsvp_max_page_requests or add a backend summary endpoint.`,
        'PAGINATION_LIMIT_REACHED', basePath, pages.length);
    }

    seenTokens.add(token);
    for (const name of PAGE_TOKEN_FIELDS) url.searchParams.delete(name);
    url.searchParams.set(field, token);
  }

  return { pages, items };
}
