-- Evidências guardadas no banco: o primeiro uso é o atestado da vacinação contra brucelose
--
-- CONTEXTO
--   Decisão D4 do plano de rastreabilidade (30/11/2026): os arquivos de evidência (fotos,
--   atestado em PDF, laudos, GTA digitalizada) ficam NO BANCO, por enquanto, e não no Storage.
--   Para o piloto, com poucos arquivos, o Storage traria mais partes móveis (chave de serviço,
--   links assinados, arquivo e registro que se desencontram, backup do banco sem os objetos) do
--   que benefício. Regra de saída: migrar para Storage privado quando o banco passar de 60% do
--   limite do plano contratado, ou quando aparecer arquivo acima de 5 MB.
--
-- ESTRUTURA
--   evidencias — um arquivo ligado a uma entidade (`entidade` = nome da tabela, `entidade_id`),
--                com o tipo detectado pelo conteúdo, o tamanho (teto de 5 MB, imposto aqui
--                também) e o SHA-256, que prova que o arquivo não mudou.
--
-- APPEND-ONLY
--   Evidência não se altera nem se apaga (PNIB §6.3/§14.1): um atestado errado se corrige anexando
--   o certo, e o anterior fica. Usa a mesma função de recusa da 0007.
--
-- SEGURANÇA
--   RLS ligado e privilégios de anon/authenticated revogados, como na 0038.
--
-- ROLLBACK
--   DROP TABLE IF EXISTS evidencias;

BEGIN;

CREATE TABLE IF NOT EXISTS evidencias (
    id             bigserial PRIMARY KEY,
    entidade       text NOT NULL,
    entidade_id    text NOT NULL,
    tipo           text NOT NULL,
    mime           text NOT NULL,
    nome_arquivo   text,
    tamanho_bytes  integer NOT NULL CHECK (tamanho_bytes > 0 AND tamanho_bytes <= 5242880),
    sha256         text NOT NULL,
    conteudo       bytea NOT NULL,
    enviado_por    text,
    enviado_em     timestamptz DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_evidencias_entidade ON evidencias (entidade, entidade_id);

DROP TRIGGER IF EXISTS trg_evidencias_imutavel ON evidencias;
CREATE TRIGGER trg_evidencias_imutavel
    BEFORE UPDATE OR DELETE ON evidencias
    FOR EACH ROW EXECUTE FUNCTION fn_recusa_alteracao();

ALTER TABLE evidencias ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        EXECUTE 'REVOKE ALL ON evidencias FROM anon, authenticated';
        EXECUTE 'CREATE POLICY negar_anon_authenticated ON public.evidencias FOR ALL TO anon, authenticated USING (false) WITH CHECK (false)';
    END IF;
END $$;

COMMIT;
