export type AuthRole = 'viewer' | 'analyst' | 'admin';

export interface AuthPrincipal {
  name: string;
  role: AuthRole;
  token: string;
}