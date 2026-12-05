-- December workbook introduces two manual-only Oklahoma stores.
alter table public.calling_tree_stores drop constraint calling_tree_stores_dealer_check;
alter table public.calling_tree_stores add constraint calling_tree_stores_dealer_check
  check (dealer in ('Connect', 'California', 'SRH', 'AMQ', 'ARM', 'ARBF', 'MAGIC', 'Gas Station', 'MONSOON'));
