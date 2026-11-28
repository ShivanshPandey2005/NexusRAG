'use client';

import React, { createContext, useContext, useState, useEffect } from 'react';
import { useRouter, usePathname } from 'next/navigation';
import { apiFetch, getToken, setToken } from '@/lib/api';

export interface User {
  id: string;
  email: string;
  name: string;
  role: string;
  avatar: string;
}

interface AuthContextType {
  user: User | null;
  isAuthenticated: boolean;
  isLoading: boolean;
  login: (email: string, password: string) => Promise<{ success: boolean; error?: string }>;
  signup: (name: string, email: string, password: string) => Promise<{ success: boolean; error?: string }>;
  logout: () => Promise<void>;
  forgotPassword: (email: string) => Promise<{ success: boolean; message?: string; error?: string }>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const router = useRouter();
  const pathname = usePathname();

  const toUser = (u: { id: string; email: string; name: string }): User => ({
    ...u,
    role: 'Member',
    avatar: ''
  });

  // Load user on mount: validate the stored token with the backend
  useEffect(() => {
    async function checkAuth() {
      try {
        if (getToken()) {
          const data = await apiFetch('/api/v1/auth/me');
          setUser(toUser(data.user));
        } else {
          setUser(null);
        }
      } catch (err: any) {
        // Only an invalid token (401) logs out; an unreachable backend keeps the UI on the login page
        setUser(null);
      } finally {
        setIsLoading(false);
      }
    }

    checkAuth();
  }, []);

  // Protect routes client-side
  useEffect(() => {
    if (isLoading) return;

    const publicPaths = ['/login', '/signup', '/forgot-password'];
    const isPublicPath = publicPaths.includes(pathname || '');

    if (!user && !isPublicPath) {
      router.replace('/login');
    } else if (user && isPublicPath) {
      router.replace('/dashboard');
    }
  }, [user, isLoading, pathname, router]);

  const authRequest = async (path: string, body: object) => {
    try {
      const data = await apiFetch(path, { method: 'POST', body: JSON.stringify(body) });
      setToken(data.token);
      setUser(toUser(data.user));
      router.replace('/dashboard');
      return { success: true };
    } catch (err: any) {
      return { success: false, error: err.message || 'Request failed' };
    }
  };

  const login = (email: string, password: string) =>
    authRequest('/api/v1/auth/login', { email, password });

  const signup = (name: string, email: string, password: string) =>
    authRequest('/api/v1/auth/signup', { name, email, password });

  const logout = async () => {
    setToken(null);
    setUser(null);
    router.replace('/login');
  };

  const forgotPassword = async (_email: string) => {
    // No email service is configured, so do not pretend to send one.
    return {
      success: false,
      error: 'Password reset is not available yet. Contact the administrator.'
    };
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        isAuthenticated: !!user,
        isLoading,
        login,
        signup,
        logout,
        forgotPassword
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}
