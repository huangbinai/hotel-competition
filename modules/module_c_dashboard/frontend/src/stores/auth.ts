import { computed, ref } from 'vue'

const TOKEN_KEY = 'hotel_mgr_token'
const USER_KEY = 'hotel_mgr_username'

const tokenRef = ref<string>(localStorage.getItem(TOKEN_KEY) || '')
const usernameRef = ref<string>(localStorage.getItem(USER_KEY) || '')

export function useAuthStore() {
  const isAuthenticated = computed(() => Boolean(tokenRef.value))

  function setSession(token: string, username: string) {
    tokenRef.value = token
    usernameRef.value = username
    localStorage.setItem(TOKEN_KEY, token)
    localStorage.setItem(USER_KEY, username)
  }

  function clearSession() {
    tokenRef.value = ''
    usernameRef.value = ''
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(USER_KEY)
  }

  return {
    token: tokenRef,
    username: usernameRef,
    isAuthenticated,
    setSession,
    clearSession
  }
}
