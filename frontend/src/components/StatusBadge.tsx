import { classes } from '../reactSupport'
import { statusLabels } from '../api'
export default function StatusBadge(props: { status: string }) {
  return (
    <>
      <span className={classes('status', props.status)}>
        <i />
        {statusLabels[props.status] || props.status}
      </span>
    </>
  )
}
