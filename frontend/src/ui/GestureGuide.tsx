import { useEffect, useState } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { diag } from '../lib/hands'

/**
 * Compact overlay displayed when live camera / optical tracking (`[G]`) is active.
 */

const CAPABILITIES: { label: string; icon: string; does: string }[] = [
  { label: 'motion', icon: '◎', does: 'lightweight optical motion cursor' },
  { label: 'vision', icon: '👁', does: 'ask “what am I holding?” or “who is behind me?”' },
  { label: 'screen', icon: '🖥', does: 'ask “what is on my screen?”' },
]

export function GestureGuide({ live }: { live: boolean }) {
  const [energy, setEnergy] = useState(0)

  useEffect(() => {
    if (!live) {
      setEnergy(0)
      return
    }
    const timer = window.setInterval(() => {
      setEnergy(diag.motionEnergy)
    }, 350)
    return () => window.clearInterval(timer)
  }, [live])

  return (
    <AnimatePresence>
      {live && (
        <motion.div
          className="gguide"
          initial={{ opacity: 0, y: 10, filter: 'blur(6px)' }}
          animate={{ opacity: 1, y: 0, filter: 'blur(0px)' }}
          exit={{ opacity: 0, y: 8, filter: 'blur(6px)', transition: { duration: 0.4 } }}
          transition={{ type: 'spring', stiffness: 260, damping: 28 }}
        >
          <div className="gguide-head">CAMERA VISION &amp; OPTICAL TRACKING</div>
          {CAPABILITIES.map((c) => (
            <div key={c.label} className="gguide-row">
              <span className="gguide-icon">{c.icon}</span>
              <span className="gguide-name">{c.label}</span>
              <span className="gguide-does">{c.does}</span>
            </div>
          ))}
          <div className="gguide-foot">
            optical motion {energy > 0 ? `(${energy})` : 'standby'} · <kbd>G</kbd> to stop
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
