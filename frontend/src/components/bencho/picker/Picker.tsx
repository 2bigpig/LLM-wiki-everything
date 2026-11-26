import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type Ref,
} from 'react'
import { motion, useReducedMotion } from 'framer-motion'
import { Check, ChevronDown } from 'lucide-react'
import './Picker.css'

type Option = { id: string; label: string }
type Props = {
  label: string
  placeholder?: string
  value: string
  options: readonly Option[]
  disabled?: boolean
  required?: boolean
  onValueChange: (value: string) => void
  triggerRef?: Ref<HTMLButtonElement>
}

// Bencho Picker 的展开列表与选择标记，由业务传入候选和当前值。
export function Picker({
  label,
  placeholder,
  value,
  options,
  disabled,
  required,
  onValueChange,
  triggerRef,
}: Props) {
  const root = useRef<HTMLDivElement>(null)
  const listId = useId()
  const reduce = useReducedMotion()
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const selection = options.find((option) => option.id === value)
  const shown = open && !disabled && options.length > 0

  useEffect(() => {
    if (!shown) return
    function outside(event: PointerEvent) {
      if (!root.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [shown])

  useEffect(() => {
    if (shown)
      document
        .getElementById(listId + '-' + active)
        ?.scrollIntoView({ block: 'nearest' })
  }, [shown, active, listId])

  function openList() {
    if (!options.length || disabled) return
    setActive(
      Math.max(
        0,
        options.findIndex((option) => option.id === value),
      ),
    )
    setOpen(true)
  }

  function choose(option: Option) {
    onValueChange(option.id)
    setOpen(false)
  }

  function key(event: KeyboardEvent<HTMLButtonElement>) {
    if (event.key === 'Escape' && shown) {
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (!shown) openList()
      else
        setActive(
          (index) =>
            (index + (event.key === 'ArrowDown' ? 1 : -1) + options.length) %
            options.length,
        )
    } else if (shown && (event.key === 'Home' || event.key === 'End')) {
      event.preventDefault()
      setActive(event.key === 'Home' ? 0 : options.length - 1)
    } else if (shown && (event.key === 'Enter' || event.key === ' ')) {
      event.preventDefault()
      if (options[active]) choose(options[active])
    }
  }

  return (
    <div
      className="bencho-picker"
      ref={root}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
      }}
    >
      <button
        type="button"
        role="combobox"
        ref={triggerRef}
        aria-label={label}
        aria-required={required}
        aria-expanded={shown}
        aria-haspopup="listbox"
        aria-controls={shown ? listId : undefined}
        aria-activedescendant={shown ? listId + '-' + active : undefined}
        disabled={disabled}
        onKeyDown={key}
        onClick={() => (shown ? setOpen(false) : openList())}
      >
        <span>{selection?.label || placeholder || label}</span>
        <ChevronDown size={15} aria-hidden="true" />
      </button>
      {shown && (
        <motion.ul
          role="listbox"
          id={listId}
          aria-label={label}
          className="bencho-picker-options"
          initial={reduce ? false : { opacity: 0, y: -4 }}
          animate={{ opacity: 1, y: 0 }}
        >
          {options.map((option, index) => (
            <li
              key={option.id}
              id={listId + '-' + index}
              role="option"
              aria-selected={value === option.id}
              data-active={active === index || undefined}
              onPointerMove={() => setActive(index)}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(option)}
            >
              <span>{option.label}</span>
              {value === option.id && (
                <motion.span
                  initial={reduce ? false : { scale: 0.8 }}
                  animate={{ scale: 1 }}
                >
                  <Check size={16} aria-hidden="true" />
                </motion.span>
              )}
            </li>
          ))}
        </motion.ul>
      )}
    </div>
  )
}
