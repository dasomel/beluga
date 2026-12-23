import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const nginxConf = readFileSync(resolve(import.meta.dirname, '..', 'nginx.conf'), 'utf8');

/** Variables the access log may contain. An allowlist, so a new variable has to be argued for here. */
const ALLOWED = new Set([
  'remote_addr',
  'time_local',
  'request_method',
  'beluga_log_path',
  'server_protocol',
  'status',
  'body_bytes_sent',
  'http_user_agent',
  'http_x_forwarded_for',
]);

interface Directive {
  args: string[];
  block?: Directive[];
}

/** Minimal nginx config parser: words, quoted strings, `;`, blocks and comments. */
function parse(conf: string): Directive[] {
  const tokens = conf.match(/#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{};]|(?:\$\{\w+\}|[^\s{};"'#])+/g) ?? [];
  const stack: Directive[][] = [[]];
  let args: string[] = [];
  for (const token of tokens) {
    if (token.startsWith('#')) continue;
    const current = stack[stack.length - 1]!;
    if (token === ';') {
      current.push({ args });
      args = [];
    } else if (token === '{') {
      const block: Directive[] = [];
      current.push({ args, block });
      stack.push(block);
      args = [];
    } else if (token === '}') {
      stack.pop();
    } else {
      args.push(/^["']/.test(token) ? token.slice(1, -1) : token);
    }
  }
  return stack[0]!;
}

const walk = (directives: Directive[]): Directive[] => directives.flatMap((d) => [d, ...walk(d.block ?? [])]);

/** Every reason the access log of this config could carry a query string; empty when it cannot. */
function accessLogProblems(conf: string): string[] {
  const top = parse(conf);
  const problems: string[] = [];
  const formats = new Map(
    top.filter((d) => d.args[0] === 'log_format').map((d) => [d.args[1], d.args.slice(2).join('')]),
  );
  const servers = top.filter((d) => d.args[0] === 'server');
  if (servers.length === 0) problems.push('no server block');
  for (const server of servers) {
    // Without its own access_log a server inherits the stock http-level one, which logs "$request".
    if (!server.block?.some((d) => d.args[0] === 'access_log')) problems.push('server has no access_log');
  }
  for (const { args } of walk(top).filter((d) => d.args[0] === 'access_log')) {
    const format = formats.get(args[2] ?? '');
    if (format === undefined) {
      problems.push(`access_log ${args.slice(1).join(' ')}: format is not defined in this file`);
      continue;
    }
    for (const match of format.matchAll(/\$(?:\{(\w+)\}|(\w+))/g)) {
      const name = (match[1] ?? match[2])!;
      if (!ALLOWED.has(name)) problems.push(`log_format ${args[2]} uses $${name}`);
    }
  }
  return problems;
}

const pathMap = parse(nginxConf).find((d) => d.args[0] === 'map' && d.args[2] === '$beluga_log_path');

describe('nginx access log never carries a query string (#9)', () => {
  it('logs only allowed variables, through a server-level access_log', () => {
    expect(accessLogProblems(nginxConf)).toEqual([]);
  });

  it.each([
    '$request',
    '$request_uri',
    '$uri$is_args$args',
    '$args',
    '$query_string',
    '$is_args',
    '$arg_code',
    '$http_referer',
    '${request}',
    '${request_uri}',
    '${args}',
    '${arg_state}',
    '${http_referer}',
  ])('detects %s added to the log format', (variable) => {
    const mutated = nginxConf.replace('$status', `${variable} $status`);
    expect(mutated).not.toBe(nginxConf);
    expect(accessLogProblems(mutated)).not.toEqual([]);
  });

  it('detects a missing server-level access_log and the stock formats', () => {
    const line = /^ *access_log .*$/m;
    expect(nginxConf).toMatch(line);
    expect(accessLogProblems(nginxConf.replace(line, ''))).toEqual(['server has no access_log']);
    for (const replacement of ['access_log /var/log/nginx/access.log;', 'access_log /var/log/nginx/access.log main;']) {
      expect(accessLogProblems(nginxConf.replace(line, replacement))).not.toEqual([]);
    }
  });

  // $uri would be /index.html after try_files, so the path is cut from the original request target.
  it.each([
    ['/auth/callback?code=secret&state=s', '/auth/callback'],
    ['/auth/callback', '/auth/callback'],
    ['/auth/callback?', '/auth/callback'],
    ['/a??code=secret', '/a'],
    ['/a?next=/b?code=secret', '/a'],
    ['/a#fragment?code=secret', '/a'],
    // Absolute-form target with an empty path: nginx sets $request_uri to the query alone.
    ['?code=secret', ''],
    // Malformed request line: $request_uri is empty.
    ['', ''],
  ])('maps request target %j to path %j', (target, path) => {
    expect(pathMap?.args[1]).toBe('$request_uri');
    const entries = pathMap?.block?.map((d) => d.args) ?? [];
    expect(entries).toEqual([
      ['default', ''],
      [expect.stringMatching(/^~/), '$log_path_only'],
    ]);
    const match = new RegExp(entries[1]![0]!.slice(1)).exec(target);
    expect(match?.groups?.log_path_only ?? '').toBe(path);
  });
});
