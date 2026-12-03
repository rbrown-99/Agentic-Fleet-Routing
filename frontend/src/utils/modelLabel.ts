/** Display names for the model deployments the backend may run the Copilot and architecture agent on. */
const LABELS: Record<string, string> = {
  'gpt-6.1-terra': 'GPT-6.1 Terra',
  'gpt-6.1-sol': 'GPT-6.1 Sol',
  'gpt-6-luna': 'GPT-6 Luna',
  'gpt-6-sol': 'GPT-6 Sol',
  'gpt-5.6-terra': 'GPT-5.6 Terra',
  'gpt-5.6-sol': 'GPT-5.6 Sol',
  'gpt-5.6-luna': 'GPT-5.6 Luna',
};

/** The deployment the shipped backend uses; shown until the server says which one it is running. */
export const DEFAULT_MODEL = 'gpt-6.1-terra';

export function modelLabel(deployment: string | null | undefined): string {
  const name = (deployment ?? '').trim();
  if (!name) return LABELS[DEFAULT_MODEL];
  return LABELS[name.toLowerCase()] ?? name;
}
