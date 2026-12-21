import type { Provider } from '@/lib/api';

export const FORMATS: { value: Provider['format']; label: string }[] = [
  { value: 'openai', label: 'OpenAI Chat' },
  { value: 'responses', label: 'OpenAI Responses' },
  { value: 'anthropic', label: 'Anthropic' },
];

export function formatLabel(format: Provider['format']): string {
  return FORMATS.find((f) => f.value === format)?.label ?? format;
}

export function isOpenCodeGo(baseUrl: string): boolean {
  try {
    const url = new URL(baseUrl.trim());
    return url.hostname === 'opencode.ai' && ['/zen/go', '/inference/go'].some(
      (prefix) => url.pathname === prefix || url.pathname.startsWith(`${prefix}/`),
    );
  } catch {
    return false;
  }
}
