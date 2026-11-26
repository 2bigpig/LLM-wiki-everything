import { ComponentPropsWithoutRef } from 'react'
import { useLiveValue, useUpdateEffect } from '../reactSupport'
import Icon from './Icon'
import './SecretInput.css'
export default function SecretInput(
  props: {} & Omit<
    ComponentPropsWithoutRef<'input'>,
    'value' | 'onChange' | 'type'
  > & { value: string; onValueChange: (value: string) => void },
) {
  const { value: _value, onValueChange: _onChange, ...inputProps } = props

  const visible = useLiveValue(false)
  useUpdateEffect(() => {
    void ((current) => {
      if (!current) visible.current = false
    })(props.value)
  }, [props.value])
  const viewVisible = visible.current
  return (
    <>
      <span className="secret-input">
        <input
          {...inputProps}
          value={props.value}
          type={viewVisible ? 'text' : 'password'}
          onChange={(event) => {
            props.onValueChange(event.currentTarget.value)
          }}
        />
        <button
          type="button"
          aria-label={viewVisible ? '隐藏密钥' : '显示密钥'}
          aria-pressed={viewVisible}
          title={viewVisible ? '隐藏密钥' : '显示密钥'}
          onClick={() => {
            visible.current = !visible.current
          }}
        >
          <Icon name={viewVisible ? 'eye-off' : 'eye'} size={18} />
        </button>
      </span>
    </>
  )
}
