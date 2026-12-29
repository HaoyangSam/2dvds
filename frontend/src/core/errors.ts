export class DomainError extends Error {
  readonly code: string;
  readonly category: string;
  readonly source: string;
  readonly details: Record<string, string>;

  constructor(
    code: string,
    message: string,
    options: { category?: string; source?: string; details?: Record<string, string> } = {},
  ) {
    super(message);
    this.name = 'DomainError';
    this.code = code;
    this.category = options.category ?? 'validation';
    this.source = options.source ?? 'core';
    this.details = options.details ?? {};
  }
}
