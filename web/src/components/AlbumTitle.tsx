/** Reserve the second line for a version such as (Deluxe) when a long title would hide it. */
export function AlbumTitle({ title }: { title: string }) {
  const edition = /^(.+?)\s+(\([^()]+\)|\[[^[\]]+\])$/u.exec(title);
  return edition ? (
    <><span className="block truncate">{edition[1]}</span> <span className="block truncate">{edition[2]}</span></>
  ) : <span className="line-clamp-2 wrap-anywhere">{title}</span>;
}
