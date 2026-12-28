import { useLayoutEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { request } from '../api/http';
import { toastError } from '../lib/ui';

const colors = {
  green: ['Зелёный', '#42d675'], blue: ['Голубой', '#65aeff'], orange: ['Мандарин', '#ff914d'],
  lavender: ['Лаванда', '#af91f5'], pink: ['Розовый', '#f782ab'], mono: ['Монохром', '#f2f2f2'],
};
export type Accent = keyof typeof colors;
export function accentHex(accent: Accent): string {
  return colors[accent]?.[1] ?? colors.green[1];
}
const path = '/api/auth/appearance';
const key = (id?: number) => ['appearance', id] as const;

export function useAccent(id?: number) {
  const { data } = useQuery({
    queryKey: key(id), enabled: id != null, staleTime: Infinity,
    queryFn: ({ signal }) => request<{accent: Accent}>('GET', path, { signal }),
  });
  const accent = data?.accent ?? 'green';
  useLayoutEffect(() => {
    const root = document.documentElement;
    for (const token of ['--color-accent', '--color-accent-strong']) root.style.setProperty(token, accentHex(accent));
  }, [accent]);
  return accent;
}

export function AccentPicker({ id }: { id: number }) {
  const current = useAccent(id);
  const client = useQueryClient();
  const save = useMutation({
    mutationFn: (accent: Accent) => request('PUT', path, { json: { accent } }),
    onMutate: async (accent) => {
      await client.cancelQueries({ queryKey: key(id) });
      client.setQueryData(key(id), { accent });
      return current;
    },
    onError: (error, _, previous) => {
      if (client.getQueryState(key(id))) client.setQueryData(key(id), { accent: previous });
      toastError(error);
    },
  });
  return <fieldset disabled={save.isPending}>
    <legend className="mb-2 font-semibold">Цвет оформления</legend>
    <div className="flex flex-wrap">{(Object.keys(colors) as Accent[]).map((name) =>
      <button key={name} type="button" aria-label={colors[name][0]} title={colors[name][0]} aria-pressed={name === current}
        className="grid size-11 place-items-center" onClick={() => save.mutate(name)}>
        <span className="size-6 rounded-full" style={{ backgroundColor: colors[name][1], outline: name === current ? '2px solid currentColor' : '', outlineOffset: 4 }} />
      </button>)}</div>
  </fieldset>;
}
