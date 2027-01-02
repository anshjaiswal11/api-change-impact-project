export interface MonitorOptions<Request> {
  serviceId?: string;
  ingestToken?: string;
  impactUrl?: string;
  environment?: string;
  apiVersion?: string;
  sampleRate?: number;
  maxPending?: number;
  flushIntervalMs?: number;
  accountId?: (request: Request) => string | undefined | null;
  identityKey?: string;
  consumerId?: (request: Request) => string | undefined | null;
  routeTemplate?: (request: Request) => string | undefined;
  dependencies?: Record<string,string>;
  fields?: {method:string;path:string;status?:number;requestFields?:string[];responseFields?:string[]};
  review?: object;
  waitUntil?: (job: Promise<void>) => void;
}

export interface Monitor<Request> {
  captureException(req: Request, error: unknown): void;
  errors(err: unknown, req: Request, res: unknown, next: (err: unknown) => void): void;
  stats(): {queued:number; delivered:number; dropped:number; pending:number;
            unsupported:number; identityErrors:number; captureErrors:number;retryAt:number;duplicateRegistrations:number};
  flush(): Promise<void>;
  close(): Promise<void>;
}

export function monitor<Request = any>(app: object, options?: MonitorOptions<Request>): Monitor<Request>;
export function observeInteractionJson(options: {
  path: string; method?: string; status?: number; accountId: (req: any) => string | undefined;
  environment: string; requestFields?: string[]; responseFields?: string[];
  sampleRate?: number; observeFrom?: string | Date; observeUntil?: string | Date;
  impactUrl?: string; maxPending?: number;
}): (request: any, response: any, next: () => void) => void;
