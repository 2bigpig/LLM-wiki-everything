import { useState } from 'react'
import { AnimatePresence, motion, useReducedMotion } from 'framer-motion'
import { CircleCheck, CircleX, X } from 'lucide-react'
import type { Notification } from '../../../state'
import './ToastStack.css'

// Bencho 的三层堆叠与弹簧定位。通知由应用提供。
const spring = { type: 'spring', stiffness: 380, damping: 34, mass: 1 } as const
const height = 84
const gap = 8
const peek = 9

export function ToastStack({
  items,
  onDismiss,
}: {
  items: readonly Notification[]
  onDismiss: (id: number) => void
}) {
  const [expanded, setExpanded] = useState(false)
  const reduce = useReducedMotion()
  const stack = items.slice(-3).reverse()
  const last = stack.length - 1
  const open = expanded || reduce
  return (
    <>
      <section
        className="tst"
        aria-label="操作通知"
        aria-live="polite"
        aria-relevant="additions text"
        data-open={open || undefined}
        style={{
          height: stack.length
            ? height + last * (open ? height + gap : peek)
            : 0,
        }}
        onPointerEnter={() => setExpanded(true)}
        onPointerLeave={() => setExpanded(false)}
        onFocus={() => setExpanded(true)}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget))
            setExpanded(false)
        }}
      >
        <AnimatePresence initial={false}>
          {stack.map((item, index) => {
            const y = (last - index) * (open ? height + gap : peek)
            const front = index === 0
            const Status = item.error ? CircleX : CircleCheck
            return (
              <motion.div
                key={item.id}
                className="tst-toast"
                data-front={front || undefined}
                data-kind={item.error ? 'error' : 'success'}
                aria-hidden={(!open && !front) || undefined}
                style={{ height, zIndex: stack.length - index }}
                initial={reduce ? false : { opacity: 0, y: y + 12 }}
                animate={{ opacity: 1, y, scale: open ? 1 : 1 - index * 0.045 }}
                exit={reduce ? undefined : { opacity: 0 }}
                transition={reduce ? { duration: 0 } : spring}
              >
                <Status className="tst-icon" size={18} aria-hidden="true" />
                <span className="tst-text">{item.text}</span>
                <button
                  className="tst-x"
                  type="button"
                  aria-label="关闭通知"
                  tabIndex={open || front ? 0 : -1}
                  onClick={() => onDismiss(item.id)}
                >
                  <X size={16} />
                </button>
              </motion.div>
            )
          })}
        </AnimatePresence>
      </section>
    </>
  )
}
