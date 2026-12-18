// No third-party Supabase project is shipped. The savings leaderboard is a
// feature of your own fork: set VITE_SUPABASE_URL + VITE_SUPABASE_ANON_KEY to
// enable it against your own project. The upload path is disabled regardless
// (see submitSavings in lib/api.ts).
export const SUPABASE_URL = import.meta.env.VITE_SUPABASE_URL || '';

// The Supabase anon key is optional at build time. When it is unset the public
// savings leaderboard is disabled rather than failing the build — this keeps
// the `openjarvis` package and desktop app buildable without coupling
// publishability to a leaderboard credential. Set VITE_SUPABASE_ANON_KEY at
// build time (from a repo secret) to enable the leaderboard.
export const SUPABASE_ANON_KEY = import.meta.env.VITE_SUPABASE_ANON_KEY ?? '';

export const LEADERBOARD_ENABLED = SUPABASE_ANON_KEY.length > 0;
