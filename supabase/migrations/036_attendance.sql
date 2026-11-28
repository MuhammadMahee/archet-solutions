-- One attendance status per team member and calendar date.
create table public.attendance_records (
  user_id uuid not null references public.portal_users(id),
  attendance_date date not null,
  status text not null check (status in ('present','absent','weekly_off','half_day')),
  revision integer not null default 1 check (revision > 0),
  updated_by uuid not null references public.portal_users(id),
  updated_at timestamptz not null default now(),
  primary key (user_id,attendance_date)
);
create index attendance_records_date on public.attendance_records(attendance_date,user_id);

create table public.attendance_history (
  id bigint generated always as identity primary key,
  user_id uuid not null references public.portal_users(id),
  attendance_date date not null,
  before_status text,
  after_status text not null,
  revision integer not null,
  changed_by uuid not null references public.portal_users(id),
  changed_at timestamptz not null default now()
);

alter table public.attendance_records enable row level security;
alter table public.attendance_history enable row level security;
revoke all on public.attendance_records,public.attendance_history from public,anon,authenticated;
grant select,insert,update on public.attendance_records to service_role;
grant select,insert on public.attendance_history to service_role;
grant usage on sequence public.attendance_history_id_seq to service_role;
