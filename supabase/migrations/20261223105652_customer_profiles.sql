create table public.customer_profiles (
    user_id uuid primary key references auth.users (id) on delete cascade,
    city text not null check (city in ('Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune')),
    address text check (length(btrim(address)) > 0),
    coordinates jsonb check (
        coordinates is null or case
            when address is not null
                and jsonb_typeof(coordinates -> 'lat') = 'number'
                and jsonb_typeof(coordinates -> 'lng') = 'number'
            then (coordinates ->> 'lat')::numeric between -90 and 90
                and (coordinates ->> 'lng')::numeric between -180 and 180
            else false
        end
    ),
    diet text not null check (diet in ('veg', 'jain', 'eggetarian', 'nonveg')),
    allergens text[] not null check (array_position(allergens, null) is null),
    budget bigint not null check (budget >= 0)
);

alter table public.customer_profiles enable row level security;
revoke all on public.customer_profiles from public, anon, authenticated;
grant select, insert, update on public.customer_profiles to authenticated;

create policy "Read own profile" on public.customer_profiles
    for select to authenticated using ((select auth.uid()) = user_id);

create policy "Create own profile" on public.customer_profiles
    for insert to authenticated with check ((select auth.uid()) = user_id);

create policy "Save own profile" on public.customer_profiles
    for update to authenticated using ((select auth.uid()) = user_id)
    with check ((select auth.uid()) = user_id);
