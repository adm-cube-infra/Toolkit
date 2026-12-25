-- Match the portal's reverse-ordered policy history query without rewriting any rows.
CREATE INDEX IF NOT EXISTS cube_saved_operations_seq ON public.operations (seq DESC) WHERE phase='saved';
