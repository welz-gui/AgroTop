-- Keepalive do banco: contador gravado por RPC, para o Supabase gratuito não pausar o projeto
--
-- CONTEXTO
--   O workflow `.github/workflows/keepalive-db.yml` chamava só `GET /health/db` (backend no
--   Cloud Run -> pooler -> SELECT). Mesmo com esse ping dando certo, o Supabase pausou o projeto
--   em 14/10, 02/11, 20/11, 25/11, 06/12 e 12/12/2026. A partir desta migration o workflow também
--   chama `POST /rest/v1/rpc/keepalive_ping` direto no gateway do Supabase, com a chave pública
--   (anon/publishable), e cada chamada GRAVA no banco.
--
-- APLICAÇÃO
--   A parte 1 foi aplicada em produção em 14/12/2026 pelo MCP (`apply_migration`, nome
--   `keepalive_ping`), com o mesmo efeito do que está abaixo (no repositório, o que cita anon/
--   authenticated fica dentro de um guarda `IF EXISTS`, como na 0042, para o CI rodar). A parte 2 foi aplicada em 15/12/2026 pelo MCP
--   (`apply_migration`, nome `keepalive_ping_revokes`). Ela deixa
--   explícita a regra de supabase/README.md ("Tabela nova nasce com RLS ligado": RLS + REVOKE na
--   mesma migration). Conferido em 14/12: em produção anon/authenticated já não têm grant nenhum
--   na tabela (o REVOKE da tabela não muda nada lá); o efeito real é tirar o EXECUTE da função
--   de `authenticated`, que ela ganhou pelos privilégios padrão do Supabase.
--
-- SEGURANÇA
--   - Tabela com RLS ligado e sem política: ninguém fora de `postgres` lê ou grava direto.
--   - REVOKE ALL na tabela: tira de anon/authenticated o TRUNCATE, que passa por cima do RLS.
--   - A função é SECURITY DEFINER com search_path vazio e só faz UPDATE na linha 1 do contador.
--     O único papel que precisa chamá-la é `anon` (o workflow); `authenticated` não.
--   - Exposição aceita: quem tiver a chave pública (que é pública por desenho) consegue somar 1
--     ao contador. Não lê nem altera nenhum dado do negócio.

-- ─── Parte 1 (aplicada em 14/12/2026) ───────────────────────────────────────────────
create table public.keepalive (
  id int primary key check (id = 1),
  ultimo_ping timestamptz not null default now(),
  total bigint not null default 0
);
alter table public.keepalive enable row level security;
insert into public.keepalive (id) values (1);

create function public.keepalive_ping() returns bigint
language sql security definer set search_path = '' as $$
  update public.keepalive set ultimo_ping = now(), total = total + 1
  where id = 1 returning total
$$;
revoke execute on function public.keepalive_ping() from public;
-- Os papéis anon/authenticated só existem no Supabase; o Postgres efêmero do CI não os tem.
-- Mesmo guarda da 0042: em produção roda igual ao que foi aplicado.
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'grant execute on function public.keepalive_ping() to anon';
  end if;
end $$;

-- ─── Parte 2 (aplicada em 15/12/2026 como keepalive_ping_revokes) ────────────────────
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    execute 'revoke all on public.keepalive from anon, authenticated';
    execute 'revoke execute on function public.keepalive_ping() from authenticated';
  end if;
end $$;
